"""Access control for the local service.

Listening on localhost is not enough: every website open in a browser can send requests there,
and so can other users of this computer.
"""

import os
import secrets
import time
from pathlib import Path
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection

COOKIE = "cgd_token"
CODE_VALID_S = 60
SITE_CODE_VALID_S = 300  # leaves time for the browser's permission prompt
SUBPROTOCOL = "cgd"


def load_or_create_token(path: Path) -> str:
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_text().strip()
    with os.fdopen(descriptor, "w") as file:
        token = secrets.token_urlsafe(32)
        file.write(token)
    return token


class Auth:
    def __init__(self, token: str, port: int, site_url: str):
        self.token = token
        self._origins = {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
        self._codes: dict[str, float] = {}
        # The published page never learns the permanent token. Its own one ends with the service.
        site = urlsplit(site_url)
        self.site_origin = f"{site.scheme}://{site.netloc}".lower()
        self._site_codes: dict[str, float] = {}
        self._site_token = secrets.token_urlsafe(32)

    def allows(self, request: HTTPConnection) -> bool:
        """Terminal clients send the token as a header, the browser sends it as a cookie."""
        origin = request.headers.get("origin")
        if origin == self.site_origin:
            return self._is_site(request)
        if origin is not None and origin not in self._origins:
            return False
        return self._is_token(request.cookies.get(COOKIE, "")) or self.has_header(request)

    def has_header(self, request: HTTPConnection) -> bool:
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        return scheme == "Bearer" and self._is_token(value)

    def new_code(self) -> str:
        """A single-use code for the browser's address bar, where the token would be exposed."""
        code = secrets.token_urlsafe(16)
        self._codes[code] = time.monotonic() + CODE_VALID_S
        return code

    def redeem(self, code: str) -> bool:
        return self._codes.pop(code, 0) > time.monotonic()

    def new_site_code(self) -> str:
        code = secrets.token_urlsafe(16)
        self._site_codes[code] = time.monotonic() + SITE_CODE_VALID_S
        return code

    def redeem_site(self, code: str) -> str | None:
        """The token for the published page, or None if the code is wrong or too old."""
        if self._site_codes.pop(code, 0) > time.monotonic():
            return self._site_token
        return None

    def _is_site(self, request: HTTPConnection) -> bool:
        """Browsers cannot add headers to a WebSocket, so the token is sent as a subprotocol."""
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        offered = [value] if scheme == "Bearer" else []
        protocols = request.headers.get("sec-websocket-protocol", "")
        offered += [p.strip() for p in protocols.split(",")]
        expected = self._site_token.encode()
        return any(secrets.compare_digest(o.encode(), expected) for o in offered)

    def _is_token(self, value: str) -> bool:
        return secrets.compare_digest(value.encode(), self.token.encode())
