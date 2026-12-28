"""Access control for the local service.

Listening on localhost is not enough: every website open in a browser can send requests there,
and so can other users of this computer.
"""

import os
import secrets
import time
from pathlib import Path

from starlette.requests import HTTPConnection

COOKIE = "cgd_token"
CODE_VALID_S = 60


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
    def __init__(self, token: str, port: int):
        self.token = token
        self._origins = {f"http://localhost:{port}", f"http://127.0.0.1:{port}"}
        self._codes: dict[str, float] = {}

    def allows(self, request: HTTPConnection) -> bool:
        """Terminal clients send the token as a header, the browser sends it as a cookie."""
        origin = request.headers.get("origin")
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

    def _is_token(self, value: str) -> bool:
        return secrets.compare_digest(value.encode(), self.token.encode())
