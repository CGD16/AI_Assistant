import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Coroutine, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import asdict, replace
from importlib.resources import files
from typing import Annotated, Any, cast

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, WebSocket
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.websockets import WebSocketDisconnect

from cgd import protocol as p
from cgd.api import preferences
from cgd.api.auth import COOKIE, Auth
from cgd.api.gpu import read_gpu
from cgd.api.scheduler import Scheduler
from cgd.api.trash import Trash
from cgd.config import Settings
from cgd.domain import telemetry
from cgd.domain.errors import RequestError, SpeechError, StorageError, ToolError
from cgd.domain.models import Fact, SessionChange, SessionInfo
from cgd.domain.schedule import Scheduled, describe
from cgd.orchestrator.service import Orchestrator
from cgd.policy.plugins import PLUGINS, RECALL, Plugins
from cgd.speech.listening import NameListener
from cgd.speech.recognition import MAX_SECONDS, SAMPLE_RATE, SpeechRecognizer
from cgd.speech.synthesis import MAX_CHARACTERS, SpeechSynthesizer
from cgd.tools import window_extension
from cgd.tools.action_log import ActionLog
from cgd.tools.attachments import Attachments
from cgd.tools.autostart import Autostart
from cgd.tools.chat_search import ChatSearch, Mode
from cgd.tools.control import ControlTools, show_windows
from cgd.tools.library import Library
from cgd.tools.memory import MemoryTools
from cgd.tools.schedule import ScheduleTools

log = logging.getLogger(__name__)

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
LOGIN_HINT = """<!doctype html><html lang="de"><meta charset="utf-8"><title>CGD</title>
<h1>Nicht angemeldet</h1><p>Öffne die Seite bitte mit dem Befehl <code>uv run cgd web</code>.</p>"""
MAX_WAITING_EVENTS = 2000
MAX_PIECE_SECONDS = 2
SHOWN_ACTIONS = 30
UNDO_SECONDS = 12.0  # a little longer than the page offers it
OWN_CLICK = (
    "CGD hat gerade selbst die Maus benutzt. Zur Sicherheit zählt dieser Klick nicht. "
    "Bitte klicke in zwei Sekunden noch einmal."
)


def create_app(
    settings: Settings,
    orchestrator: Orchestrator,
    auth: Auth,
    gpu_share: Callable[[], Awaitable[float | None]],
    attachments: Attachments,
    speech: SpeechRecognizer,
    voice: SpeechSynthesizer,
    memory: MemoryTools,
    plugins: Plugins,
    control: ControlTools,
    actions: ActionLog,
    prepare_model: Callable[[], Coroutine[Any, Any, None]] | None = None,
    library: Library | None = None,
    chats: ChatSearch | None = None,
    schedule: ScheduleTools | None = None,
    scheduler: Scheduler | None = None,
    autostart: Autostart | None = None,
) -> FastAPI:
    preferences_file = settings.data_dir / "preferences.json"
    trash = Trash(orchestrator, attachments, UNDO_SECONDS)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncGenerator[None]:
        loading = asyncio.create_task(prepare_model()) if prepare_model else None
        if library:
            library.start()
        trash.start()
        if scheduler:
            scheduler.start()
        yield
        if loading:
            loading.cancel()
        trash.close()
        if scheduler:
            await scheduler.aclose()
        await orchestrator.aclose()
        await asyncio.to_thread(control.close)
        if library:
            await asyncio.to_thread(library.close)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Rejects foreign host names that a website has pointed at 127.0.0.1 (DNS rebinding).
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-cache"
        return response

    def signed_in(request: Request) -> None:
        if not auth.allows(request):
            raise HTTPException(401, "Nicht angemeldet.")

    def by_user() -> None:
        """The assistant must not change by a mouse click what it may do."""
        if control.could_be_own_click:
            raise HTTPException(409, OWN_CLICK)

    protected = [Depends(signed_in)]
    only_user = [*protected, Depends(by_user)]

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"app": "cgd"}

    @app.post("/api/login-code")
    async def login_code(request: Request) -> dict[str, str]:
        if not auth.has_header(request):
            raise HTTPException(401)
        return {"code": auth.new_code()}

    @app.get("/login")
    async def login(code: str) -> Response:
        if not auth.redeem(code):
            return HTMLResponse(LOGIN_HINT, status_code=401)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE, auth.token, max_age=365 * 86400, httponly=True, samesite="strict"
        )
        return response

    @app.get("/")
    async def index(request: Request) -> Response:
        if not auth.allows(request):
            return HTMLResponse(LOGIN_HINT, status_code=401)
        page = files("cgd").joinpath("web/index.html").read_text("utf-8")
        if not preferences.load(preferences_file).sidebar:
            # Already in the page, so that the sidebar does not flash up on every start.
            page = page.replace("<body>", '<body class="collapsed">', 1)
        return HTMLResponse(page)

    @app.get("/api/sessions", dependencies=protected)
    async def sessions(archived: bool = False) -> list[p.SessionView]:
        return [p.SessionView(**_session(s)) for s in orchestrator.sessions(archived=archived)]

    @app.patch("/api/sessions/{session_id}", dependencies=protected)
    async def change_session(session_id: int, change: p.SessionChange) -> dict[str, bool]:
        """Only for the user: the assistant has no tool that leads here."""
        given = cast(SessionChange, change.model_dump(exclude_unset=True))
        with _problems():
            orchestrator.change(session_id, given)
        return {"changed": True}

    @app.post("/api/sessions/{session_id}/trash", dependencies=only_user)
    async def trash_session(session_id: int) -> p.Trashed:
        """Only for the user. It is deleted for good after `UNDO_SECONDS`."""
        with _problems():
            return p.Trashed(files=trash.put(session_id))

    @app.put("/api/sessions/{session_id}/trash", dependencies=only_user)
    async def choose_files(session_id: int, choice: p.TrashChoice) -> dict[str, bool]:
        with _problems():
            trash.choose_files(session_id, choice.with_files)
        return {"changed": True}

    @app.delete("/api/sessions/{session_id}/trash", dependencies=protected)
    async def restore_session(session_id: int) -> dict[str, bool]:
        with _problems():
            trash.restore(session_id)
        return {"restored": True}

    @app.get("/api/groups", dependencies=protected)
    async def groups() -> list[p.GroupView]:
        return [p.GroupView(**asdict(g)) for g in orchestrator.groups()]

    @app.post("/api/groups", dependencies=protected)
    async def add_group(new: p.NewGroup) -> p.GroupView:
        with _problems():
            return p.GroupView(**asdict(orchestrator.add_group(new.kind, new.name)))

    @app.patch("/api/groups/{group_id}", dependencies=protected)
    async def rename_group(group_id: int, new: p.GroupName) -> dict[str, bool]:
        with _problems():
            orchestrator.rename_group(group_id, new.name)
        return {"changed": True}

    @app.delete("/api/groups/{group_id}", dependencies=protected)
    async def delete_group(group_id: int) -> dict[str, bool]:
        with _problems():
            orchestrator.delete_group(group_id)
        return {"deleted": True}

    @app.get("/api/search", dependencies=protected)
    async def search_chats(
        q: Annotated[str, Query(max_length=300)], mode: Mode = "hybrid", archived: bool = True
    ) -> p.FoundChats:
        """For the sidebar. Reads only what is saved, and the texts stay on this computer."""
        if chats is None:
            return p.FoundChats(chats=[])
        with _problems():
            found, note = await asyncio.to_thread(chats.find, q, mode, archived)
        return p.FoundChats(
            chats=[
                p.FoundChat(
                    **_session(f.session), kind=f.kind, turn_id=f.turn_id, pieces=list(f.pieces)
                )
                for f in found
            ],
            note=note,
        )

    @app.get("/api/sessions/{session_id}/files", dependencies=protected)
    async def session_files(session_id: int) -> list[str]:
        try:
            return attachments.named_in(orchestrator.questions(session_id))
        except (RequestError, StorageError) as e:
            raise HTTPException(409, str(e)) from e

    @app.delete("/api/sessions/{session_id}", dependencies=only_user)
    async def delete_session(session_id: int, files: bool = False) -> dict[str, bool]:
        """Only for the user: the assistant has no tool that leads here."""
        try:
            added = attachments.named_in(orchestrator.questions(session_id)) if files else []
            orchestrator.delete(session_id)
            for name in added:
                attachments.delete(name)
        except (RequestError, StorageError, ToolError) as e:
            raise HTTPException(409, str(e)) from e
        return {"deleted": True}

    @app.get("/api/memory", dependencies=protected)
    async def facts() -> list[p.FactView]:
        return [_fact_view(fact) for fact in memory.facts()]

    @app.post("/api/memory", dependencies=only_user)
    async def add_fact(fact: p.FactText) -> p.FactView:
        with _problems():
            return _fact_view(memory.add(fact.text))

    @app.put("/api/memory/{number}", dependencies=only_user)
    async def change_fact(number: int, fact: p.FactText) -> p.FactView:
        with _problems():
            return _fact_view(memory.change(number, fact.text))

    @app.delete("/api/memory/{number}", dependencies=only_user)
    async def delete_fact(number: int) -> dict[str, bool]:
        with _problems():
            memory.delete(number)
        return {"deleted": True}

    if schedule:
        _add_schedule(app, schedule, scheduler, protected, only_user)

    def plugins_view() -> p.PluginsView:
        states = plugins.states()
        if library:
            with _problems():
                status = library.status()
            states = [
                replace(s, hint=f"{s.hint} {status}".strip()) if s.id == RECALL else s
                for s in states
            ]
        return p.PluginsView(
            plugins=[p.PluginView.model_validate(asdict(s)) for s in states],
            actions=[p.ActionView.model_validate(a) for a in actions.latest(SHOWN_ACTIONS)],
        )

    @app.get("/api/plugins", dependencies=protected)
    async def all_plugins() -> p.PluginsView:
        return plugins_view()

    @app.put("/api/plugins/{plugin}", dependencies=protected)
    async def switch_plugin(plugin: str, switch: p.PluginSwitch) -> p.PluginsView:
        """Only for the user: the assistant has no tool that leads here."""
        if plugin not in PLUGINS:
            raise HTTPException(404, "Dieses Plugin gibt es nicht.")
        if switch.is_on:
            by_user()  # turning something off always works
        with _problems():
            await asyncio.to_thread(plugins.turn, plugin, switch.is_on)
        return plugins_view()

    @app.get("/api/traces", dependencies=protected)
    async def traces() -> list[p.TraceView]:
        return [
            p.TraceView(
                session_id=t.session_id,
                at=t.at,
                question=t.question,
                entries=[p.TraceEntry(kind=kind, text=text) for kind, text in t.entries],
            )
            for t in orchestrator.traces()
        ]

    @app.get("/api/control", dependencies=protected)
    async def control_checks() -> list[p.CheckView]:
        """What the mouse and keyboard control needs, and what is missing."""
        checks = await asyncio.to_thread(control.checks)
        return [
            p.CheckView(name=name, is_met=is_met, hint=hint, fix=fix)
            for name, is_met, hint, fix in checks
        ]

    @app.post("/api/control/windows", dependencies=only_user)
    async def recognise_windows() -> list[p.CheckView]:
        with _problems():
            await asyncio.to_thread(show_windows)
        return await control_checks()

    @app.post("/api/control/extension", dependencies=only_user)
    async def recognise_all_windows() -> list[p.CheckView]:
        """Only for the user: the extension lets every program of theirs read the titles."""
        with _problems():
            await asyncio.to_thread(window_extension.install)
        return await control_checks()

    @app.get("/api/status", dependencies=protected)
    async def status() -> p.Status:
        share, gpu = await asyncio.gather(gpu_share(), read_gpu())
        return p.Status(
            assistant_name=settings.assistant_name,
            model=settings.model,
            context_tokens=settings.context_tokens,
            model_gpu_share=share,
            gpu=gpu,
            speak_answers=settings.speak_answers,
            listen_for_name=settings.listen_for_name,
            preferences=preferences.load(preferences_file),
        )

    @app.put("/api/preferences", dependencies=protected)
    async def change_preferences(changed: p.Preferences) -> p.Preferences:
        """Only what is given changes."""
        before = preferences.load(preferences_file)
        changed = before.model_copy(update=changed.model_dump(exclude_unset=True))
        if changed.voice_critical and not before.voice_critical:
            by_user()
        with _problems():
            preferences.save(preferences_file, changed)
        return changed

    def in_background() -> bool:
        return autostart is not None and autostart.is_this

    def autostart_view() -> p.AutostartView:
        is_possible = autostart is not None and autostart.is_possible
        is_on = is_possible and autostart is not None and autostart.is_on
        can_restart = is_on and in_background()
        return p.AutostartView(is_possible=is_possible, is_on=is_on, can_restart=can_restart)

    @app.get("/api/autostart", dependencies=protected)
    async def get_autostart() -> p.AutostartView:
        return await asyncio.to_thread(autostart_view)

    @app.put("/api/autostart", dependencies=only_user)
    async def change_autostart(switch: p.PluginSwitch) -> p.AutostartView:
        if autostart is None:
            raise HTTPException(409, "Der Autostart geht hier nicht.")
        with _problems():
            await asyncio.to_thread(autostart.turn_on if switch.is_on else autostart.turn_off)
        return await asyncio.to_thread(autostart_view)

    @app.post("/api/autostart/restart", dependencies=only_user)
    async def restart() -> dict[str, bool]:
        """Load the current version. The page connects again by itself."""
        if autostart is None or not await asyncio.to_thread(in_background):
            raise HTTPException(409, "CGD läuft gerade nicht im Hintergrund.")
        if orchestrator.is_busy:
            raise HTTPException(409, "Bitte warte, bis die laufende Antwort fertig ist.")
        with _problems():
            await asyncio.to_thread(autostart.restart)
        return {"restarts": True}

    @app.post("/api/files", dependencies=protected)
    async def add_file(request: Request, name: str) -> dict[str, str]:
        try:
            return {"path": await attachments.save(name, request.stream())}
        except ToolError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/speech/prepare", dependencies=protected)
    async def prepare_speech() -> dict[str, int]:
        """Called when a recording begins, so that the model is ready when it ends."""
        try:
            await asyncio.to_thread(speech.prepare)
        except SpeechError as e:
            raise HTTPException(409, str(e)) from e
        return {"sample_rate": SAMPLE_RATE, "max_seconds": MAX_SECONDS}

    @app.post("/api/speech", dependencies=protected)
    async def recognise_speech(request: Request) -> dict[str, str]:
        """The recording is only kept in memory and forgotten afterwards."""
        recording = bytearray()
        async for chunk in request.stream():
            recording += chunk
            if len(recording) > (MAX_SECONDS + 1) * SAMPLE_RATE * 2:
                raise HTTPException(413, "Die Aufnahme ist zu lang.")
        start = time.monotonic()
        try:
            text = await asyncio.to_thread(speech.transcribe, bytes(recording))
            telemetry.note(
                "speech.heard",
                seconds=time.monotonic() - start,
                audio_s=len(recording) / SAMPLE_RATE / 2,
                chars=len(text),
            )
            return {"text": text}
        except SpeechError as e:
            raise HTTPException(409, str(e)) from e

    @app.websocket("/api/listen")
    async def listen(socket: WebSocket) -> None:
        """Receives the microphone in pieces and reports when the assistant is called."""
        if not auth.allows(socket):
            await socket.close(1008)
            return
        await socket.accept()
        listener = NameListener(
            speech,
            settings.assistant_name,
            settings.question_pause_s,
            conversation_pause_s=settings.conversation_pause_s,
        )
        speech_state = (False, False)
        try:
            while (message := await socket.receive())["type"] == "websocket.receive":
                piece = message.get("bytes")
                if piece is None:
                    # The page also says when the assistant works or speaks, what it speaks,
                    # and whether questions need its name.
                    match message.get("text"):
                        case "busy" | "idle" as state:
                            listener.is_busy = state == "busy"
                        case "asks" | "asked" as state:
                            listener.is_asking = state == "asks"
                        case "direct" | "named" as state:
                            listener.is_direct = state == "direct"
                            speech_state = (False, False)
                        case str() as said if said.startswith("say:"):
                            listener.says(said[4:][:MAX_CHARACTERS])
                        case _:
                            listener.reset()
                            speech_state = (False, False)
                elif len(piece) > SAMPLE_RATE * 2 * MAX_PIECE_SECONDS:
                    await socket.close(1009)
                    return
                else:
                    heard = await asyncio.to_thread(listener.hear, piece)
                    if (listener.is_speech, listener.is_long) != speech_state:
                        speech_state = listener.is_speech, listener.is_long
                        await socket.send_json(
                            {"is_speech": listener.is_speech, "is_long": listener.is_long}
                        )
                    if heard:
                        await socket.send_json(asdict(heard))
        except SpeechError as e:
            log.warning("Listening ended: %s", e)
            await socket.close(1011, "Das Zuhören wurde beendet: Die Spracherkennung ging nicht.")
        except WebSocketDisconnect:
            pass

    @app.post("/api/speak", dependencies=protected)
    async def speak(request: Request) -> Response:
        """A part of an answer as a WAV file, or 204 if it contains nothing to read aloud."""
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > MAX_CHARACTERS * 4:
                raise HTTPException(413, "Der Text ist zu lang.")
        text = content.decode("utf-8", "replace")
        if len(text) > MAX_CHARACTERS:
            raise HTTPException(413, "Der Text ist zu lang.")
        try:
            sound = await asyncio.to_thread(voice.speak, text)
        except SpeechError as e:
            raise HTTPException(409, str(e)) from e
        return Response(sound, media_type="audio/wav") if sound else Response(status_code=204)

    @app.websocket("/ws")
    async def websocket(socket: WebSocket) -> None:
        if not auth.allows(socket):
            await socket.close(1008)
            return
        await socket.accept()

        def may_be_critical() -> bool:
            return preferences.load(preferences_file).voice_critical

        await _serve_client(socket, orchestrator, control, may_be_critical)

    app.mount("/static", StaticFiles(packages=[("cgd", "web")]))
    return app


def _add_schedule(
    app: FastAPI,
    schedule: ScheduleTools,
    scheduler: Scheduler | None,
    protected: list[Any],
    only_user: list[Any],
) -> None:
    """New entries are made in a conversation, where the user says what is wanted and when."""

    @app.get("/api/schedule", dependencies=protected)
    async def entries() -> list[p.ScheduledView]:
        return list(map(_scheduled_view, schedule.entries()))

    @app.put("/api/schedule/{number}", dependencies=only_user)
    async def pause(number: int, switch: p.PauseSwitch) -> dict[str, bool]:
        with _problems():
            schedule.pause(number, switch.is_paused)
        return {"changed": True}

    @app.delete("/api/schedule/{number}", dependencies=only_user)
    async def delete(number: int) -> dict[str, bool]:
        with _problems():
            schedule.delete(number)
        return {"deleted": True}

    @app.post("/api/schedule/{number}/seen", dependencies=only_user)
    async def seen(number: int) -> dict[str, bool]:
        with _problems():
            schedule.seen(number)
        return {"changed": True}

    @app.post("/api/schedule/{number}/run", dependencies=only_user)
    async def run(number: int) -> dict[str, bool]:
        if scheduler is None:
            raise HTTPException(409, "Geplante Aufgaben laufen gerade nicht.")
        try:
            scheduler.run_now(number)
        except (RequestError, ToolError, StorageError) as e:
            raise HTTPException(409, str(e)) from e
        return {"started": True}


def _scheduled_view(entry: Scheduled) -> p.ScheduledView:
    return p.ScheduledView(
        id=entry.id,
        kind=entry.kind,
        text=entry.text,
        when=describe(entry.rule),
        next_at=entry.next_at,
        is_paused=entry.is_paused,
        told_at=entry.told_at,
        is_missed=entry.is_missed,
        session_id=entry.session_id,
    )


@contextmanager
def _problems() -> Generator[None]:
    try:
        yield
    except RequestError as e:
        raise HTTPException(404, str(e)) from e
    except (ToolError, StorageError) as e:
        raise HTTPException(409, str(e)) from e


def _session(session: SessionInfo) -> dict[str, Any]:
    return {**asdict(session), "is_pinned": session.pinned_at is not None}


def _fact_view(fact: Fact) -> p.FactView:
    return p.FactView(**asdict(fact))


async def _serve_client(
    socket: WebSocket,
    orchestrator: Orchestrator,
    control: ControlTools,
    may_be_critical: Callable[[], bool],
) -> None:
    # A client that reads too slowly is disconnected. It gets a new snapshot when it reconnects.
    waiting: asyncio.Queue[p.ServerEvent | None] = asyncio.Queue(MAX_WAITING_EVENTS)

    def send(event: p.ServerEvent) -> None:
        if waiting.full():
            orchestrator.detach(send)
            waiting.get_nowait()
            waiting.put_nowait(None)
        else:
            waiting.put_nowait(event)

    async def write() -> None:
        while (event := await waiting.get()) is not None:
            await socket.send_text(event.model_dump_json())
        await socket.close(1013)

    async def read() -> None:
        while True:
            text = await socket.receive_text()
            try:
                event = p.client_event.validate_json(text)
                _handle(event, orchestrator, control, may_be_critical, send)
            except ValidationError:
                send(p.ErrorEvent(message="Ungültige oder zu lange Nachricht."))
            except (RequestError, StorageError) as e:
                send(p.ErrorEvent(message=str(e)))

    tasks = [asyncio.create_task(write()), asyncio.create_task(read())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            error = task.exception()
            if error and not isinstance(error, WebSocketDisconnect):
                raise error
    finally:
        orchestrator.detach(send)
        control.set_own_focus(send, False)
        for task in tasks:
            task.cancel()
        # Unlike `gather`, `wait` passes on a cancellation from outside unchanged.
        await asyncio.wait(tasks)


def _handle(
    event: p.ClientEvent,
    orchestrator: Orchestrator,
    control: ControlTools,
    may_be_critical: Callable[[], bool],
    send: Callable[..., None],
) -> None:
    match event:
        case p.Attach():
            orchestrator.attach(send, event.session_id)
        case p.InputText():
            orchestrator.submit(send, event.text, event.profile, agent=event.agent)
        case p.CancelTask():
            orchestrator.cancel(event.task_id)
        case p.DecideApproval():
            if event.decision != "deny" and control.could_be_own_click:
                raise RequestError(OWN_CLICK)
            secret = event.secret.get_secret_value()
            control.user_answered()
            orchestrator.decide(
                send, event.step_id, event.decision, secret, approval=event.approval
            )
        case p.AnswerAloud():
            orchestrator.answer_aloud(
                send, event.step_id, event.approval, event.text, may_be_critical=may_be_critical()
            )
            control.user_answered()
        case p.WindowFocus():
            control.set_own_focus(send, event.has_focus)
        case p.OpenProject():
            if control.could_be_own_click:
                raise RequestError(OWN_CLICK)
            orchestrator.open_project(send, event.folder, event.minutes)
        case p.RevokeGrant():
            orchestrator.revoke(send)
        case p.UndoStep():
            orchestrator.undo(send, event.step_id)
