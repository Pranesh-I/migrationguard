import re
from hashlib import sha256
from hmac import compare_digest, digest
from secrets import token_urlsafe
from typing import Annotated, TypeGuard

from fastapi import Header, Request, Response
from redis.exceptions import RedisError

from app.core.settings import Settings

SESSION_COOKIE = "migrationguard_session"
CSRF_SEED_COOKIE = "migrationguard_csrf_seed"
CSRF_HEADER = "X-CSRF-Token"
_COOKIE_PATH = "/api/v1"
_CSRF_SEED_TTL = 600
_TOKEN_FORMAT = re.compile(r"[A-Za-z0-9_-]{43}")
_CSRF_FORMAT = re.compile(r"[a-f0-9]{64}")
_RATE_BUCKETS = 4096

# Counter and expiration change together; rejected requests cannot grow the counter.
_COUNT_ATTEMPT = """
local count = tonumber(redis.call('GET', KEYS[1]) or '0')
if count >= tonumber(ARGV[1]) then
    return math.max(1, redis.call('TTL', KEYS[1]))
end
if count == 0 then
    redis.call('SET', KEYS[1], 1, 'EX', ARGV[2])
else
    redis.call('INCR', KEYS[1])
end
return 0
"""


class AuthError(Exception):
    def __init__(
        self, status_code: int, code: str, message: str, *, retry_after: int | None = None
    ) -> None:
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retry_after = retry_after


def valid_token(token: str | None) -> TypeGuard[str]:
    return token is not None and _TOKEN_FORMAT.fullmatch(token) is not None


def _set_cookie(
    response: Response, settings: Settings, name: str, value: str, max_age: int
) -> None:
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        name,
        value,
        max_age=max_age,
        expires=0 if max_age == 0 else None,
        path=_COOKIE_PATH,
        secure=settings.app_origin.scheme == "https",
        httponly=True,
        samesite="lax",
    )


def set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    _set_cookie(response, settings, SESSION_COOKIE, token, settings.session_ttl_seconds)
    _set_cookie(response, settings, CSRF_SEED_COOKIE, "", 0)


def clear_auth_cookies(response: Response, settings: Settings) -> None:
    for name in (SESSION_COOKIE, CSRF_SEED_COOKIE):
        _set_cookie(response, settings, name, "", 0)


def _browser_seed(request: Request) -> str | None:
    session = request.cookies.get(SESSION_COOKIE)
    if valid_token(session):
        return session
    seed = request.cookies.get(CSRF_SEED_COOKIE)
    return seed if valid_token(seed) else None


def _csrf_for_seed(seed: str) -> str:
    return digest(seed.encode("ascii"), b"migrationguard/browser-csrf/v1", "sha256").hex()


def issue_csrf_token(request: Request, response: Response) -> str:
    seed = _browser_seed(request)
    response.headers["Cache-Control"] = "no-store"
    if seed is None:
        seed = token_urlsafe(32)
        _set_cookie(response, request.app.state.settings, CSRF_SEED_COOKIE, seed, _CSRF_SEED_TTL)
    return _csrf_for_seed(seed)


def require_browser_mutation(
    request: Request, csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER)] = None
) -> None:
    settings: Settings = request.app.state.settings
    expected_origin = str(settings.app_origin).removesuffix("/")
    if request.headers.getlist("origin") != [expected_origin]:
        raise AuthError(403, "invalid_origin", "Request origin is not allowed")

    seed = _browser_seed(request)
    if (
        seed is None
        or csrf_token is None
        or not _CSRF_FORMAT.fullmatch(csrf_token)
        or not compare_digest(csrf_token, _csrf_for_seed(seed))
    ):
        raise AuthError(403, "invalid_csrf", "Missing or invalid CSRF token")


def limit_auth(request: Request) -> None:
    settings: Settings = request.app.state.settings
    broker = request.app.state.broker
    if broker is None:
        raise AuthError(503, "auth_unavailable", "Authentication is temporarily unavailable")

    host = request.client.host if request.client else "unknown"
    bucket = int.from_bytes(sha256(host.encode()).digest()[:2], "big") % _RATE_BUCKETS
    operation = request.url.path.rsplit("/", 1)[-1]
    key = f"migrationguard:auth-rate:v1:{operation}:{bucket}"
    try:
        retry_after = broker.eval(
            _COUNT_ATTEMPT, 1, key, settings.auth_rate_limit, settings.auth_rate_window_seconds
        )
    except RedisError:
        raise AuthError(
            503, "auth_unavailable", "Authentication is temporarily unavailable"
        ) from None
    if retry_after:
        raise AuthError(429, "rate_limited", "Too many attempts", retry_after=retry_after)
