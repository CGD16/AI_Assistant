"""How local clients find the service and sign in."""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

import httpx
from websockets.exceptions import WebSocketException
from websockets.sync.client import ClientConnection, connect

from cgd import protocol as p


class ServiceError(Exception):
    """The service cannot be used. The message is safe to show to the user."""


class Service:
    def __init__(self, port: int, token_file: Path):
        self._address = f"localhost:{port}"
        self._token_file = token_file
        # Proxy settings from the environment must not apply to local requests.
        self._http = httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False, timeout=10)
        self._port = port

    def is_running(self) -> bool:
        try:
            return self._http.get("/api/health", timeout=2).json() == {"app": "cgd"}
        except (httpx.HTTPError, ValueError):
            return False

    def login_url(self) -> str:
        code = self._request("POST", "/api/login-code").json()["code"]
        return f"http://{self._address}/login?code={code}"

    def sessions(self) -> list[p.SessionView]:
        data = self._request("GET", "/api/sessions").json()
        return [p.SessionView.model_validate(s) for s in data]

    def session_files(self, session_id: int) -> list[str]:
        return self._request("GET", f"/api/sessions/{session_id}/files").json()

    def delete_session(self, session_id: int, *, files: bool) -> None:
        self._request("DELETE", f"/api/sessions/{session_id}?files={str(files).lower()}")

    def facts(self) -> list[p.FactView]:
        return [p.FactView.model_validate(f) for f in self._request("GET", "/api/memory").json()]

    def delete_fact(self, number: int) -> None:
        self._request("DELETE", f"/api/memory/{number}")

    def scheduled(self) -> list[p.ScheduledView]:
        data = self._request("GET", "/api/schedule").json()
        return [p.ScheduledView.model_validate(entry) for entry in data]

    def status(self) -> p.Status:
        return p.Status.model_validate(self._request("GET", "/api/status").json())

    @contextmanager
    def attach(self, session_id: int | None) -> Generator[ClientConnection]:
        try:
            with connect(
                f"ws://127.0.0.1:{self._port}/ws",
                additional_headers=self._headers(),
                proxy=None,
                max_size=None,
            ) as socket:
                send(socket, p.Attach(session_id=session_id))
                yield socket
        except (OSError, WebSocketException) as e:
            raise ServiceError("Die Verbindung zum CGD-Dienst wurde unterbrochen.") from e

    def _request(self, method: str, path: str) -> httpx.Response:
        try:
            response = self._http.request(method, path, headers=self._headers())
            if response.status_code == 409:
                raise ServiceError(response.json()["detail"])
            return response.raise_for_status()
        except httpx.HTTPError as e:
            raise ServiceError(f"Der CGD-Dienst antwortet nicht: {e}") from e

    def _headers(self) -> dict[str, str]:
        try:
            return {"Authorization": f"Bearer {self._token_file.read_text().strip()}"}
        except OSError as e:
            raise ServiceError(f"Zugangsdatei fehlt: {self._token_file}") from e


def send(socket: ClientConnection, event: p.ClientEvent) -> None:
    socket.send(event.model_dump_json())
