"""Forward only the GitHub webhook path to a loopback API."""

from argparse import ArgumentParser
from contextlib import closing
from http import HTTPStatus
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer

WEBHOOK_PATH = "/api/v1/webhooks/github"
MAX_BODY_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 4096
FORWARDED_HEADERS = ("Content-Type", "X-Hub-Signature-256", "X-GitHub-Event", "X-GitHub-Delivery")


class WebhookIngress(BaseHTTPRequestHandler):
    upstream_port: int | None = None

    def setup(self) -> None:
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_: object) -> None:
        """Keep request paths and other webhook data out of the development log."""

    def _respond(self, status: int, body: bytes = b"") -> None:
        self.send_response(status)
        if status == HTTPStatus.METHOD_NOT_ALLOWED:
            self.send_header("Allow", "POST")
        if body:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_POST(self) -> None:
        if self.path != WEBHOOK_PATH:
            self._respond(HTTPStatus.NOT_FOUND)
            return
        if self.upstream_port is None:
            self._respond(HTTPStatus.SERVICE_UNAVAILABLE)
            return
        lengths = self.headers.get_all("Content-Length", [])
        if self.headers.get_all("Transfer-Encoding") or len(lengths) != 1:
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        value = lengths[0]
        if len(value) > 8 or not value.isascii() or not value.isdecimal():
            self._respond(HTTPStatus.BAD_REQUEST)
            return
        length = int(value)
        if length > MAX_BODY_BYTES:
            self._respond(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        headers = {}
        for name in FORWARDED_HEADERS:
            values = self.headers.get_all(name, [])
            if len(values) > 1:
                self._respond(HTTPStatus.BAD_REQUEST)
                return
            if values:
                headers[name] = values[0]
        try:
            body = self.rfile.read(length)
            if len(body) != length:
                self._respond(HTTPStatus.BAD_REQUEST)
                return
            with closing(HTTPConnection("127.0.0.1", self.upstream_port, timeout=5)) as api:
                api.request("POST", WEBHOOK_PATH, body=body, headers=headers)
                response = api.getresponse()
                status = response.status
                result = response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, HTTPException):
            self._respond(HTTPStatus.BAD_GATEWAY)
            return
        self._respond(status, result if len(result) <= MAX_RESPONSE_BYTES else b"")

    def do_GET(self) -> None:
        status = HTTPStatus.NOT_FOUND
        if self.path == WEBHOOK_PATH:
            status = HTTPStatus.METHOD_NOT_ALLOWED
        self._respond(status)

    do_HEAD = do_GET
    do_OPTIONS = do_GET


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--upstream-port", type=int, help="Loopback port serving the API")
    options = parser.parse_args()
    if options.upstream_port is not None and not 0 < options.upstream_port < 65536:
        parser.error("--upstream-port must be a valid TCP port")
    WebhookIngress.upstream_port = options.upstream_port
    with HTTPServer(("127.0.0.1", 18061), WebhookIngress) as relay:
        relay.serve_forever()
