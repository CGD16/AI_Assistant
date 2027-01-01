import asyncio
import os
import stat
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from starlette.websockets import WebSocketDisconnect
from test_autostart import Systemd

from cgd import protocol as p
from cgd.api import server
from cgd.api.auth import Auth, load_or_create_token
from cgd.api.scheduler import Scheduler
from cgd.api.server import create_app
from cgd.api.trash import Trash
from cgd.config import Settings
from cgd.domain.errors import RequestError, SpeechError
from cgd.domain.models import Finished, TextDelta
from cgd.llm.fake import FakeEmbedder, FakeModel
from cgd.orchestrator.service import Orchestrator
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import RECALL, Plugins
from cgd.speech.listening import Heard, NameListener
from cgd.speech.recognition import SpeechRecognizer
from cgd.speech.synthesis import SpeechSynthesizer
from cgd.storage.store import SqliteStore
from cgd.tools import attachments, window_extension
from cgd.tools.action_log import ActionLog
from cgd.tools.attachments import Attachments
from cgd.tools.autostart import Autostart
from cgd.tools.chat_search import ChatSearch
from cgd.tools.control import ControlTools
from cgd.tools.desktop import DesktopTools
from cgd.tools.fake_desktop import FakeDesktop
from cgd.tools.files import FileTools
from cgd.tools.library import Library
from cgd.tools.memory import MemoryTools
from cgd.tools.recall import RecallTools
from cgd.tools.registry import ToolRegistry
from cgd.tools.sandbox import Sandbox
from cgd.tools.schedule import Schedule, ScheduleTools
from cgd.tools.system import SystemTools
from cgd.tools.web import WebTools

TOKEN = "geheim"
BEARER = {"Authorization": f"Bearer {TOKEN}"}
ORIGIN = "http://localhost:8765"
# The test client would otherwise send "testserver", which is always rejected.
HOST = {"Host": "localhost:8765"}


class FakeSpeech(SpeechRecognizer):
    def __init__(self) -> None:
        super().__init__(Path("/gibt/es/nicht"), "de")

    def transcribe(self, recording: bytes, hint: str = "") -> str:
        return f"{len(recording)} Bytes"


def silent(title: str, text: str, replaces: int = 0) -> int:
    return 0


class FakeVoice(SpeechSynthesizer):
    def speak(self, markdown: str) -> bytes:
        return super().speak(markdown) if markdown == "Hallo" else markdown.strip("-").encode()


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    store = SqliteStore(tmp_path)
    model = FakeModel([TextDelta("Hallo"), Finished("stop", 1, 1, 1.0)])
    settings = Settings()

    async def share() -> float:
        return 1.0

    scope = FileScope([], settings.write_dir, settings.data_dir)
    plugins = Plugins(tmp_path / "plugins.json")
    actions = ActionLog(tmp_path / "actions.jsonl")
    control = ControlTools(FakeDesktop(), plugins, actions, 3)
    tools = ToolRegistry(
        FileTools(scope, settings.data_dir / "undo"),
        WebTools("http://127.0.0.1:1"),
        Sandbox(scope, settings.data_dir / "runs"),
        DesktopTools(scope),
        memory := MemoryTools(store),
        SystemTools(scope),
        control,
        RecallTools(store, FakeEmbedder(is_installed=False), scope),
        schedule := ScheduleTools(store),
    )
    orchestrator = Orchestrator(
        model,
        store,
        settings,
        "s",
        "s",
        tools,
        AssistantPolicy(scope, plugins),
        store,
        plugins,
        actions,
    )
    prepared: list[bool] = []

    async def prepare() -> None:
        prepared.append(True)
        await asyncio.sleep(60)  # must delay neither the start nor the end

    app = create_app(
        settings,
        orchestrator,
        Auth(TOKEN, 8765),
        share,
        Attachments(scope),
        FakeSpeech(),
        FakeVoice(Path("/gibt/es/nicht")),
        memory,
        plugins,
        control,
        actions,
        prepare,
        chats=ChatSearch(store, FakeEmbedder(is_installed=False)),
        schedule=schedule,
        scheduler=Scheduler(orchestrator, schedule, actions, silent, lambda: "free"),
        autostart=Autostart(tmp_path / "systemd", systemd := Systemd()),
    )
    app.state.prepared = prepared
    app.state.schedule = schedule
    app.state.systemd = systemd
    app.state.control = control
    with TestClient(app, base_url=ORIGIN) as client:
        yield client
    store.close()


def test_loads_the_model_on_start_without_waiting_for_it(client: TestClient):
    assert client.get("/api/sessions", headers=BEARER).status_code == 200
    assert cast(FastAPI, client.app).state.prepared == [True]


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
        socket.send_json({"type": "input.text", "text": "Hi", "agent": False})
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


def test_added_files_are_stored_as_copies(client: TestClient):
    def add(name: str, content: bytes = b"x") -> str:
        response = client.post("/api/files", params={"name": name}, content=content, headers=BEARER)
        return response.json().get("path") or response.json()["detail"]

    work = Settings().write_dir
    assert add("Foto [1].jpg", b"eins") == "anhaenge/Foto _1_.jpg"
    assert add("Foto [1].jpg", b"zwei") == "anhaenge/Foto _1_-2.jpg"
    assert (work / "anhaenge/Foto _1_.jpg").read_bytes() == b"eins"
    assert add("../../a\nb") == "anhaenge/.._.._a_b"
    assert add("..") == "anhaenge/datei"
    assert len(add("ä" * 300 + ".pdf").encode()) < 200
    before = sorted((work / "anhaenge").iterdir())
    for name in (".env", "id_rsa", "Passwörter.txt"):
        assert "geschützt" in (answer := add(name)) or "verboten" in answer
    assert sorted((work / "anhaenge").iterdir()) == before


def test_files_that_are_too_large_leave_nothing_behind(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(attachments, "MAX_BYTES", 10)
    response = client.post("/api/files?name=a.txt", content=b"x" * 11, headers=BEARER)
    assert response.status_code == 400 and "zu groß" in response.json()["detail"]
    assert not list((Settings().write_dir / "anhaenge").iterdir())


def test_websites_cannot_add_files(client: TestClient):
    evil = {**BEARER, "Origin": "https://evil.example"}
    for headers in ({}, evil):
        assert client.post("/api/files?name=a", content=b"x", headers=headers).status_code == 401
    assert not (Settings().write_dir / "anhaenge").exists()


def test_deleting_a_session_keeps_or_removes_added_files(client: TestClient):
    folder = Settings().write_dir / "anhaenge"

    def ask(text: str) -> None:
        with client.websocket_connect("/ws", headers={**HOST, **BEARER}) as socket:
            socket.send_json({"type": "session.attach", "session_id": None})
            socket.send_json({"type": "input.text", "text": text})
            while socket.receive_json()["type"] != "task.finished":
                pass

    for name in ("a.txt", "b.txt", "fremd.txt"):
        client.post("/api/files", params={"name": name}, content=b"x", headers=BEARER)
    ask("Lies\n\n[Anhang: anhaenge/a.txt]\n[Anhang: anhaenge/weg.txt]\n[Anhang: anhaenge/../b.txt]")
    ask("Lies\n\n[Anhang: anhaenge/b.txt]")
    assert client.delete("/api/sessions/1").status_code == 401
    assert client.get("/api/sessions/1/files", headers=BEARER).json() == ["anhaenge/a.txt"]
    assert client.delete("/api/sessions/1?files=true", headers=BEARER).status_code == 200
    assert {p.name for p in folder.iterdir()} == {"b.txt", "fremd.txt"}
    assert client.delete("/api/sessions/2", headers=BEARER).status_code == 200
    assert {p.name for p in folder.iterdir()} == {"b.txt", "fremd.txt"}
    assert client.get("/api/sessions", headers=BEARER).json() == []
    assert client.delete("/api/sessions/2", headers=BEARER).status_code == 409


def test_recordings_are_recognised_for_signed_in_clients_only(client: TestClient):
    assert client.post("/api/speech", content=bytes(100)).status_code == 401
    evil = {**BEARER, "Origin": "https://evil.example"}
    assert client.post("/api/speech", content=bytes(100), headers=evil).status_code == 401
    answer = client.post("/api/speech", content=bytes(100), headers=BEARER)
    assert answer.json() == {"text": "100 Bytes"}
    too_long = bytes(32_000 * 302)
    assert client.post("/api/speech", content=too_long, headers=BEARER).status_code == 413
    missing = client.post("/api/speech/prepare", headers=BEARER)
    assert missing.status_code == 409 and "get-speech" in missing.json()["detail"]


def test_answers_are_read_aloud(client: TestClient):
    assert client.post("/api/speak", content="Text").status_code == 401
    sound = client.post("/api/speak", content="Text", headers=BEARER)
    assert (sound.content, sound.headers["content-type"]) == (b"Text", "audio/wav")
    assert client.post("/api/speak", content="---", headers=BEARER).status_code == 204
    assert client.post("/api/speak", content="ä" * 2001, headers=BEARER).status_code == 413
    missing = client.post("/api/speak", content="Hallo", headers=BEARER)
    assert missing.status_code == 409 and "get-speech" in missing.json()["detail"]


def test_listening_for_the_name(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    def hear(listener: NameListener, piece: bytes) -> Heard | None:
        listener.is_speech = piece == b"Rede"
        if piece == b"kaputt":
            raise SpeechError("Whisper")
        assert listener.is_busy
        return Heard(called=True, command="Hilfe") if piece == b"Ruf" else None

    monkeypatch.setattr(NameListener, "hear", hear)
    evil = {**HOST, **BEARER, "Origin": "https://evil.example"}
    for headers in (HOST, evil):
        with (
            pytest.raises(WebSocketDisconnect),
            client.websocket_connect("/api/listen", headers=headers),
        ):
            pass
    for last, code in ((b"kaputt", 1011), (bytes(64_001), 1009)):
        with client.websocket_connect("/api/listen", headers={**HOST, **BEARER}) as socket:
            socket.send_text("busy")
            socket.send_bytes(b"nichts")
            socket.send_text("reset")
            socket.send_bytes(b"Rede")
            assert socket.receive_json() == {"is_speech": True, "is_long": False}
            socket.send_bytes(b"Ruf")
            assert socket.receive_json() == {"is_speech": False, "is_long": False}
            assert socket.receive_json() == {
                "called": True,
                "command": "Hilfe",
                "is_name_alone": False,
                "is_stop": False,
            }
            socket.send_bytes(last)
            with pytest.raises(WebSocketDisconnect) as closed:
                socket.receive_json()
            assert closed.value.code == code


def test_memory_can_be_viewed_changed_and_deleted(client: TestClient):
    for method, path in (("GET", ""), ("POST", ""), ("PUT", "/1"), ("DELETE", "/1")):
        assert client.request(method, f"/api/memory{path}", json={"text": "x"}).status_code == 401
    client.headers.update(BEARER)
    added = client.post("/api/memory", json={"text": "Mag Tee"}).json()
    assert (added["id"], added["source"], added["session_id"]) == (1, "manual", None)
    changed = client.put("/api/memory/1", json={"text": "Mag Kaffee"}).json()
    assert [f["text"] for f in client.get("/api/memory").json()] == ["Mag Kaffee"]
    refused = client.post("/api/memory", json={"text": "Mein Passwort ist hunter2"})
    assert refused.status_code == 409 and "Passwort" in refused.json()["detail"]
    assert client.delete("/api/memory/1").status_code == 409
    assert client.delete(f"/api/memory/{changed['id']}").json() == {"deleted": True}
    assert client.get("/api/memory").json() == []


def test_the_sidebar_stays_collapsed_and_changes_nothing_else(client: TestClient):
    Settings().data_dir.mkdir()
    client.headers.update(BEARER)
    assert "<body>" in client.get("/").text
    client.put("/api/preferences", json={"avatar": "female"})
    assert client.put("/api/preferences", json={"sidebar": False}).status_code == 200
    assert '<body class="collapsed">' in client.get("/").text
    client.put("/api/preferences", json={"avatar": "male"})
    saved = client.get("/api/status").json()["preferences"]
    assert saved["sidebar"] is False and saved["avatar"] == "male"
    client.put("/api/preferences", json={"sidebar": True})
    assert "<body>" in client.get("/").text


def test_the_chosen_face_is_kept(client: TestClient):
    Settings().data_dir.mkdir()
    assert client.put("/api/preferences", json={"avatar": "female"}).status_code == 401
    client.headers.update(BEARER)

    def avatar() -> str:
        return client.get("/api/status").json()["preferences"]["avatar"]

    assert avatar() == "male"
    assert client.put("/api/preferences", json={"avatar": "female"}).status_code == 200
    assert avatar() == "female"
    assert client.put("/api/preferences", json={"avatar": "../token"}).status_code == 422
    assert avatar() == "female"
    # A damaged file must not keep the page from working.
    (Settings().data_dir / "preferences.json").write_text("{")
    assert avatar() == "male"
    for face in ("male", "female"):
        picture = client.get(f"/static/avatars/{face}.jpeg")
        assert picture.headers["content-type"] == "image/jpeg"


def test_the_settings_show_the_state_of_the_index(tmp_path: Path):
    store = SqliteStore(tmp_path)
    plugins = Plugins(tmp_path / "plugins.json")
    scope = FileScope([], tmp_path / "w", tmp_path)
    library = Library(store, FakeEmbedder(), scope, lambda: plugins.is_on(RECALL))
    none = cast(Any, None)
    control = ControlTools(FakeDesktop(), plugins, ActionLog(tmp_path / "log"), 3)

    class Idle:
        async def aclose(self) -> None: ...

        def trashed(self) -> list[int]:
            return []

    app = create_app(
        Settings(), cast(Any, Idle()), Auth(TOKEN, 8765), none, none, none, none, none, plugins,
        control, ActionLog(tmp_path / "log"), None, library,
    )  # fmt: skip
    with TestClient(app, base_url=ORIGIN) as client:
        states = client.get("/api/plugins", headers=BEARER).json()["plugins"]
        hint = next(s["hint"] for s in states if s["id"] == RECALL)
        assert hint.endswith("0 Dokumente im Index.")
    assert not any(t.name == "library" for t in threading.enumerate())  # ends with the service
    store.close()


def test_plugins_are_switched_only_by_the_user(client: TestClient):
    assert client.get("/api/plugins").status_code == 401
    assert client.get("/api/traces").status_code == 401
    assert client.get("/api/traces", headers=BEARER).json() == []
    assert client.put("/api/plugins/control", json={"is_on": True}).status_code == 401
    control: ControlTools = client.app.state.control  # type: ignore[attr-defined]
    states = client.get("/api/plugins", headers=BEARER).json()["plugins"]
    assert {s["id"]: s["is_on"] for s in states}["control"] is False
    control._last_use = time.monotonic()  # pyright: ignore[reportPrivateUsage]
    # CGD could have clicked there itself: it may close something, but not open it.
    path = "/api/plugins/control"
    assert client.put(path, json={"is_on": True}, headers=BEARER).status_code == 409
    assert client.put(path, json={"is_on": False}, headers=BEARER).status_code == 200
    control._last_use = float("-inf")  # pyright: ignore[reportPrivateUsage]
    changed = client.put(path, json={"is_on": True}, headers=BEARER).json()
    assert {s["id"]: s["is_on"] for s in changed["plugins"]}["control"] is True
    assert changed["actions"][0]["action"] == "Plugin eingeschaltet"
    assert client.put("/api/plugins/x", json={"is_on": True}, headers=BEARER).status_code == 404
    names = [check["name"] for check in client.get("/api/control", headers=BEARER).json()]
    assert "Eingabewächter" in names


def test_own_clicks_do_not_approve_anything(client: TestClient):
    control: ControlTools = client.app.state.control  # type: ignore[attr-defined]
    with client.websocket_connect("/ws", headers=BEARER | HOST) as socket:
        socket.send_json({"type": "window.focus", "has_focus": True})
        control._last_use = time.monotonic()  # pyright: ignore[reportPrivateUsage]
        socket.send_json({"type": "approval.decide", "step_id": 1, "decision": "enable"})
        assert "zählt dieser Klick nicht" in socket.receive_json()["message"]
        assert control._own_focus  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]
    assert not control._own_focus  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]


def test_a_password_is_sent_but_never_printed():
    event = p.DecideApproval(step_id=1, decision="once", secret=SecretStr("geheim9"))
    assert "geheim9" not in repr(event) and '"secret":"geheim9"' in event.model_dump_json()


def test_only_the_user_lets_programs_tell_their_windows(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    changed: list[bool] = []
    monkeypatch.setattr(server, "show_windows", lambda: changed.append(True))
    monkeypatch.setattr(window_extension, "install", lambda: changed.append(True))
    assert client.post("/api/control/extension").status_code == 401
    assert client.post("/api/control/windows").status_code == 401
    evil = {**BEARER, "Origin": "https://evil.example"}
    assert client.post("/api/control/windows", headers=evil).status_code == 401
    assert not changed
    checks = client.post("/api/control/windows", headers=BEARER).json()
    assert changed == [True] and checks
    assert client.post("/api/control/extension", headers=BEARER).json()
    assert changed == [True, True]


def test_critical_actions_by_voice_are_only_turned_on_by_the_user(client: TestClient):
    Settings().data_dir.mkdir()
    client.headers.update(BEARER)
    control: ControlTools = client.app.state.control  # type: ignore[attr-defined]
    path, on = "/api/preferences", {"avatar": "male", "voice_critical": True}
    assert client.get("/api/status").json()["preferences"]["voice_critical"] is False
    control._last_use = time.monotonic()  # pyright: ignore[reportPrivateUsage]
    assert client.put(path, json=on).status_code == 409
    control._last_use = float("-inf")  # pyright: ignore[reportPrivateUsage]
    assert client.put(path, json=on).status_code == 200
    control._last_use = time.monotonic()  # pyright: ignore[reportPrivateUsage]
    assert client.put(path, json={"avatar": "female", "voice_critical": True}).status_code == 200
    assert client.put(path, json={"voice_critical": False}).status_code == 200  # always works
    assert client.get("/api/status").json()["preferences"]["voice_critical"] is False


def test_a_spoken_answer_needs_the_request_it_belongs_to(client: TestClient):
    with client.websocket_connect("/ws", headers=BEARER | HOST) as socket:
        said = {"type": "approval.say", "step_id": 1, "text": "Ja"}
        socket.send_json(said)
        assert "Ungültige" in socket.receive_json()["message"]
        socket.send_json(said | {"approval": "abc"})
        assert "schon entschieden" in socket.receive_json()["message"]


def test_searching_chats_needs_the_sign_in_and_names_the_place(client: TestClient):
    assert client.get("/api/search", params={"q": "x"}).status_code == 401
    with client.websocket_connect("/ws", headers={**BEARER, **HOST}) as socket:
        socket.send_json({"type": "session.attach", "session_id": None})
        socket.send_json({"type": "input.text", "text": "Wo ist mein Fahrrad?"})
        while socket.receive_json()["type"] != "task.finished":
            pass
    found = client.get("/api/search", params={"q": "fahrrad"}, headers=BEARER).json()
    (chat,) = found["chats"]
    assert (
        chat["title"] == "Wo ist mein Fahrrad?"
        and chat["turn_id"]
        and "get-search" in found["note"]
    )
    assert chat["pieces"] == ["Wo ist mein ", "Fahrrad", "? Hallo"]
    for wrong in ({"q": "x" * 301}, {"q": "x", "mode": "alles"}):
        assert client.get("/api/search", params=wrong, headers=BEARER).status_code == 422


def test_chats_are_renamed_and_pinned(client: TestClient):
    assert client.patch("/api/sessions/1", json={"is_pinned": True}).status_code == 401
    assert client.patch("/api/sessions/1", json={}, headers=BEARER).status_code == 404
    with client.websocket_connect("/ws", headers={**BEARER, **HOST}) as socket:
        socket.send_json({"type": "session.attach", "session_id": None})
        socket.send_json({"type": "input.text", "text": "Hi"})
        while socket.receive_json()["type"] != "task.finished":
            pass
        change = {"title": "  Mein \n Titel ", "is_pinned": True}
        assert client.patch("/api/sessions/1", json=change, headers=BEARER).status_code == 200
        while socket.receive_json()["type"] != "sessions.changed":
            pass
    (chat,) = client.get("/api/sessions", headers=BEARER).json()
    assert (chat["title"], chat["title_is_custom"], chat["is_pinned"]) == ("Mein Titel", True, True)
    assert chat["pinned_at"]
    assert client.patch("/api/sessions/1", json={"title": " "}, headers=BEARER).status_code == 200
    (chat,) = client.get("/api/sessions", headers=BEARER).json()
    assert (chat["title"], chat["title_is_custom"], chat["is_pinned"]) == ("Hi", False, True)
    too_long = client.patch("/api/sessions/1", json={"title": "x" * 201}, headers=BEARER)
    assert too_long.status_code == 422


def ask_something(client: TestClient, text: str) -> None:
    with client.websocket_connect("/ws", headers={**BEARER, **HOST}) as socket:
        socket.send_json({"type": "session.attach", "session_id": None})
        socket.send_json({"type": "input.text", "text": text})
        while socket.receive_json()["type"] != "task.finished":
            pass


def test_chats_are_sorted_into_groups_and_archived(client: TestClient):
    ask_something(client, "Hi")
    chat = "/api/sessions/1"

    def change(**values: Any) -> int:
        return client.patch(chat, json=values, headers=BEARER).status_code

    assert client.get("/api/groups").status_code == 401
    new = {"kind": "project", "name": " Reise  nach Rom "}
    group = client.post("/api/groups", json=new, headers=BEARER).json()
    assert group["name"] == "Reise nach Rom"
    again = {"kind": "project", "name": "reise nach rom"}
    assert client.post("/api/groups", json=again, headers=BEARER).json() == group
    blank = {"kind": "section", "name": " "}
    assert client.post("/api/groups", json=blank, headers=BEARER).status_code == 404
    assert change(project_id=group["id"], is_unread=True) == 200
    assert change(section_id=group["id"]) == change(project_id=99) == 404
    (found,) = client.get("/api/sessions", headers=BEARER).json()
    assert found["project_id"] == group["id"] and found["is_unread"]
    assert change(is_archived=True) == 200
    assert client.get("/api/sessions", headers=BEARER).json() == []
    (found,) = client.get("/api/sessions?archived=true", headers=BEARER).json()
    assert found["is_archived"] and found["project_id"] == group["id"]
    assert client.delete(f"/api/groups/{group['id']}", headers=BEARER).status_code == 200
    (found,) = client.get("/api/sessions?archived=true", headers=BEARER).json()
    assert found["project_id"] is None


def test_deleting_a_chat_can_be_undone_for_a_moment(client: TestClient):
    ask_something(client, "Hi")
    trash = "/api/sessions/1/trash"
    assert client.post(trash).status_code == 401
    assert client.delete(trash, headers=BEARER).status_code == 404
    assert client.post(trash, headers=BEARER).json() == {"files": []}
    assert client.post(trash, headers=BEARER).status_code == 200  # pressed twice
    assert client.get("/api/sessions", headers=BEARER).json() == []
    assert client.get("/api/search?q=hi", headers=BEARER).json()["chats"] == []
    assert client.patch("/api/sessions/1", json={}, headers=BEARER).status_code == 404
    with client.websocket_connect("/ws", headers={**BEARER, **HOST}) as socket:
        socket.send_json({"type": "session.attach", "session_id": 1})
        assert socket.receive_json()["type"] == "error"
    assert client.delete(trash, headers=BEARER).status_code == 200
    assert len(client.get("/api/sessions", headers=BEARER).json()) == 1


def test_deleted_chats_are_removed_after_a_moment_at_the_end_and_after_a_crash():
    gone: list[Any] = []

    class Chats:
        def questions(self, number: int) -> list[str]:
            return [f"Hallo {number}"]

        def trash(self, number: int) -> None: ...

        def restore(self, number: int) -> None: ...

        def delete(self, number: int) -> None:
            gone.append(number)

        def trashed(self) -> list[int]:
            return [9]

    class Copies:
        def named_in(self, messages: list[str]) -> list[str]:
            return messages

        def delete(self, name: str) -> None:
            gone.append(name)

    async def scenario() -> None:
        trash = Trash(cast(Any, Chats()), cast(Any, Copies()), 0.05)
        trash.start()
        assert gone == [9]  # without asking about its files again
        assert trash.put(1) == ["Hallo 1"]
        trash.choose_files(1, True)
        trash.put(2)
        trash.restore(2)
        await asyncio.sleep(0.1)
        assert gone == [9, 1, "Hallo 1"]
        with pytest.raises(RequestError, match="endgültig"):
            trash.restore(1)
        trash.put(3)
        trash.close()
        assert gone[-1] == 3
        await asyncio.sleep(0.1)
        assert gone.count(3) == 1

    asyncio.run(scenario())


def test_scheduled_entries_are_shown_and_changed_only_by_the_user(client: TestClient):
    assert client.get("/api/schedule").status_code == 401
    schedule = cast(ScheduleTools, cast(FastAPI, client.app).state.schedule)
    undo: list[str] = []
    for kind in ("reminder", "task"):
        given = {"kind": kind, "text": kind, "time": "08:00", "repeat": "daily"}
        wanted = Schedule.model_validate(given)
        schedule.execute(wanted, undo.append)
    entries = client.get("/api/schedule", headers=BEARER).json()
    assert [(e["kind"], e["when"]) for e in entries] == [
        ("reminder", "täglich um 08:00 Uhr"),
        ("task", "täglich um 08:00 Uhr"),
    ]
    paused = client.put("/api/schedule/1", json={"is_paused": True}, headers=BEARER)
    assert paused.status_code == 200 and schedule.entry(1).is_paused
    assert client.post("/api/schedule/1/run", headers=BEARER).status_code == 409  # no task
    assert client.post("/api/schedule/2/run", headers=BEARER).status_code == 200
    assert client.delete("/api/schedule/1", headers=BEARER).status_code == 200
    assert client.delete("/api/schedule/1", headers=BEARER).status_code == 409
    control: ControlTools = client.app.state.control  # type: ignore[attr-defined]
    control._last_use = time.monotonic()  # pyright: ignore[reportPrivateUsage]
    assert client.delete("/api/schedule/2", headers=BEARER).status_code == 409  # CGD's own click


def test_autostart_is_switched_only_by_the_user(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(Autostart, "is_possible", True)
    assert client.put("/api/autostart", json={"is_on": True}).status_code == 401
    assert client.get("/api/autostart", headers=BEARER).json()["is_on"] is False
    for is_on in (True, False):
        changed = client.put("/api/autostart", json={"is_on": is_on}, headers=BEARER)
        assert changed.json() == {"is_possible": True, "is_on": is_on, "can_restart": False}
    control = cast(ControlTools, cast(FastAPI, client.app).state.control)
    control._last_use = time.monotonic()  # pyright: ignore[reportPrivateUsage]
    own = client.put("/api/autostart", json={"is_on": True}, headers=BEARER)
    assert own.status_code == 409  # CGD could have clicked there itself


def test_restart_only_in_the_background_and_without_cutting_off_an_answer(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(Autostart, "is_possible", True)
    state = cast(FastAPI, client.app).state
    systemd = cast(Systemd, state.systemd)
    path = "/api/autostart/restart"
    client.put("/api/autostart", json={"is_on": True}, headers=BEARER)
    assert client.post(path).status_code == 401
    assert client.post(path, headers=BEARER).status_code == 409  # belongs to a window
    systemd.main_process = os.getpid()
    assert client.get("/api/autostart", headers=BEARER).json()["can_restart"] is True
    with monkeypatch.context() as busy:
        busy.setattr(Orchestrator, "is_busy", True)
        assert "Antwort" in client.post(path, headers=BEARER).json()["detail"]
    assert not any(call.startswith("restart") for call in systemd.calls)
    assert client.post(path, headers=BEARER).status_code == 200
    assert systemd.calls[-1].startswith("restart --no-block")
