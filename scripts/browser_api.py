"""In-memory same-origin session client for local operator scripts."""

import json
from http.cookiejar import CookieJar
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

from import_snapshot import _NoRedirect


class BrowserAPI:
    def __init__(self, origin):
        self.origin = origin
        self.opener = build_opener(HTTPCookieProcessor(CookieJar()), _NoRedirect())
        self.csrf = None

    def request(self, path, body=None, *, method=None, timeout=15):
        method = method or ("POST" if body is not None else "GET")
        headers = {}
        if method != "GET":
            if self.csrf is None:
                self.csrf = self.request("/auth/csrf")["csrf_token"]
            headers = {
                "Origin": self.origin, "X-CSRF-Token": self.csrf,
                "Content-Type": "application/json",
            }
        data = json.dumps(body).encode() if body is not None else None
        request = Request(f"{self.origin}/api/v1{path}", data=data, headers=headers, method=method)
        with self.opener.open(request, timeout=timeout) as response:
            return None if response.status == 204 else json.load(response)

    def login(self, email, password):
        account = self.request("/auth/login", {"email": email, "password": password})
        self.csrf = None  # The session cookie replaces the anonymous CSRF seed.
        return account

    def register(self, payload):
        account = self.request("/auth/register", payload)
        self.csrf = None
        return account

    def find(self, path, *, filters=None, **match):
        filters = dict(filters or {})
        while True:
            page = self.request(f"{path}?{urlencode(filters)}")
            found = next((
                row for row in page["items"]
                if all(row[field] == value for field, value in match.items())
            ), None)
            if found is not None or page["next_cursor"] is None:
                return found
            filters["cursor"] = page["next_cursor"]
