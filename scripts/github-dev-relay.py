"""Serve the dedicated GitHub webhook ingress until the handler is available."""

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer

WEBHOOK_PATH = "/api/v1/webhooks/github"


class WebhookIngress(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(5)
        super().setup()

    def log_message(self, *_: object) -> None:
        """Keep request paths and other webhook data out of the development log."""

    def _respond(self, status: HTTPStatus) -> None:
        self.send_response(status)
        if status == HTTPStatus.METHOD_NOT_ALLOWED:
            self.send_header("Allow", "POST")
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def do_POST(self) -> None:
        status = HTTPStatus.NOT_FOUND
        if self.path == WEBHOOK_PATH:
            status = HTTPStatus.SERVICE_UNAVAILABLE
        self._respond(status)

    def do_GET(self) -> None:
        status = HTTPStatus.NOT_FOUND
        if self.path == WEBHOOK_PATH:
            status = HTTPStatus.METHOD_NOT_ALLOWED
        self._respond(status)

    do_HEAD = do_GET
    do_OPTIONS = do_GET


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 18061), WebhookIngress) as relay:
        relay.serve_forever()
