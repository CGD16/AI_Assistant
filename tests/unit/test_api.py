import runpy
import stat
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from cgd.api.auth import Auth, load_or_create_token
from cgd.api.server import create_app
from cgd.config import Settings
from cgd.domain.models import Finished, TextDelta
from cgd.llm.fake import FakeModel
from cgd.orchestrator.service import Orchestrator
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.storage.store import SqliteStore
from cgd.tools.files import FileTools
from cgd.tools.registry import ToolRegistry
from cgd.tools.web import WebTools

TOKEN = "geheim"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
ORIGIN = "http://localhost:8765"
# The test client would otherwise send "testserver", which is always rejected.
HOST = {"Host": "localhost:8765"}


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    store = SqliteStore(tmp_path)
    model = FakeModel([TextDelta("Hallo"), Finished("stop", 1, 1, 1.0)])
    settings = Settings()

    async def share() -> float:
        return 1.0

    scope = FileScope([], settings.write_dir, settings.data_dir)
    tools = ToolRegistry(
        FileTools(scope, settings.data_dir / "undo"), WebTools("http://127.0.0.1:1")
    )
    orchestrator = Orchestrator(model, store, settings, "s", "s", tools, AssistantPolicy(scope))
    app = create_app(settings, orchestrator, Auth(TOKEN, 8765, settings.site_url), share)
    with TestClient(app, base_url=ORIGIN) as client:
        yield client
    store.close()


def test_browser_signs_in_once_with_a_single_use_code(client: TestClient):
    assert client.get("/").status_code == 401
    assert client.get("/api/sessions").status_code == 401
    code = client.post("/api/login-code", headers=BEARER).json()["code"]
    page = client.get("/login", params={"code": code})
    assert page.status_code == 200 and "Neues Gespräch" in page.text
    assert client.get("/api/sessions").json() == []
    client.cookies.clear()
    assert client.get("/login", params={"code": code}).status_code == 401


def test_cookie_is_protected_and_cannot_create_codes(client: TestClient):
    code = client.post("/api/login-code", headers=BEARER).json()["code"]
    cookie = client.get("/login", params={"code": code}, follow_redirects=False).headers[
        "set-cookie"
    ]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie
    assert client.post("/api/login-code").status_code == 401


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer falsch"},
        {**BEARER, "Origin": "https://evil.example"},
        {**BEARER, "Origin": "http://localhost:3000"},
        {**BEARER, "Host": "evil.example"},
    ],
)
def test_foreign_websites_cannot_connect(client: TestClient, headers: dict[str, str]):
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws", headers={**HOST, **headers}),
    ):
        pass


def test_chat_over_websocket(client: TestClient):
    with client.websocket_connect("/ws", headers={**HOST, **BEARER, "Origin": ORIGIN}) as socket:
        socket.send_text("unsinn")
        assert socket.receive_json()["type"] == "error"
        socket.send_json({"type": "session.attach", "session_id": 99})
        assert "gibt es nicht" in socket.receive_json()["message"]
        for event in ({"type": "approval.decide", "decision": "once"}, {"type": "step.undo"}):
            socket.send_json({**event, "step_id": 1})
            assert socket.receive_json()["type"] == "error"
        socket.send_json({"type": "session.attach", "session_id": None})
        assert socket.receive_json()["turns"] == []
        socket.send_json({"type": "input.text", "text": "Hi"})
        kinds = [socket.receive_json()["type"] for _ in range(4)]
    assert kinds == ["session.snapshot", "sessions.changed", "text.delta", "task.finished"]
    assert client.get("/api/sessions", headers=BEARER).json()[0]["title"] == "Hi"


def test_page_only_loads_its_own_files(client: TestClient):
    code = client.post("/api/login-code", headers=BEARER).json()["code"]
    page = client.get("/login", params={"code": code})
    assert "script-src 'self'" in page.headers["content-security-policy"]
    for name in ("app.js", "style.css", "icon.svg", "vendor/marked.js", "vendor/purify.js"):
        assert client.get(f"/static/{name}").status_code == 200


def test_token_file_is_private_and_reused(tmp_path: Path):
    path = tmp_path / "token"
    token = load_or_create_token(path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_or_create_token(path) == token


# The published page

SITE = {"Origin": "https://cgd16.github.io"}


def pair(client: TestClient) -> str:
    code = client.post("/api/site-code", headers=BEARER).json()["code"]
    answer = client.post("/api/site-login", headers=SITE, json={"code": code})
    assert client.post("/api/site-login", headers=SITE, json={"code": code}).status_code == 401
    return answer.json()["token"]


def test_published_page_gets_access_only_after_pairing(client: TestClient):
    preflight = client.options("/api/site-login", headers=SITE)
    assert preflight.headers["access-control-allow-origin"] == SITE["Origin"]
    # Not even the permanent token helps, and the page cannot create a code for itself.
    assert client.get("/api/sessions", headers={**SITE, **BEARER}).status_code == 401
    assert client.post("/api/site-code", headers={**SITE, **BEARER}).status_code == 401
    token = pair(client)
    assert token != TOKEN
    bearer = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/sessions", headers={**SITE, **bearer}).json() == []
    assert client.post("/api/site-code", headers={**SITE, **bearer}).status_code == 401
    protocols = {"Sec-WebSocket-Protocol": f"cgd, {token}"}
    with client.websocket_connect("/ws", headers={**HOST, **SITE, **protocols}) as socket:
        assert socket.accepted_subprotocol == "cgd"
        socket.send_json({"type": "session.attach", "session_id": None})
        assert socket.receive_json()["turns"] == []


def test_access_of_the_published_page_is_useless_elsewhere(client: TestClient):
    token = pair(client)
    for origin in ({"Origin": "https://evil.example"}, {"Origin": ORIGIN}, {}):
        headers = {**origin, "Authorization": f"Bearer {token}"}
        answer = client.get("/api/sessions", headers=headers)
        assert answer.status_code == 401
        assert "access-control-allow-origin" not in answer.headers
        protocols = {"Sec-WebSocket-Protocol": f"cgd, {token}"}
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/ws", headers={**HOST, **origin, **protocols}),
        ):
            pass
    code = client.post("/api/site-code", headers=BEARER).json()["code"]
    evil = client.post(
        "/api/site-login", headers={"Origin": "https://evil.example"}, json={"code": code}
    )
    assert evil.status_code == 403
    assert client.get("/login", params={"code": code}).status_code == 401


def test_published_page_is_built_from_the_local_one(tmp_path: Path):
    script = Path(__file__).parents[2] / "deploy" / "site" / "build.py"
    runpy.run_path(str(script))["build"](tmp_path)
    page = (tmp_path / "index.html").read_text()
    assert "/static/" not in page and "cgd-online" in page and "script-src 'self'" in page
    assert (tmp_path / "app.js").exists() and (tmp_path / "vendor" / "purify.js").exists()
