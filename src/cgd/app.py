"""Composition root and command line."""

import argparse
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from collections.abc import Generator
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path

import uvicorn
from pydantic import ValidationError

from cgd.api.auth import Auth, load_or_create_token
from cgd.api.scheduler import Scheduler
from cgd.api.server import create_app
from cgd.clients.connection import Service, ServiceError
from cgd.clients.terminal import Terminal
from cgd.config import USER_CONFIG, Settings
from cgd.domain import telemetry
from cgd.domain.errors import ModelError, SpeechError, StorageError, ToolError
from cgd.llm.embedding import LocalEmbedder
from cgd.llm.gateway import ModelGateway
from cgd.llm.ollama import OllamaModel
from cgd.orchestrator.service import Orchestrator
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope, display, outermost
from cgd.policy.plugins import RECALL, Plugins
from cgd.speech.recognition import SpeechRecognizer
from cgd.speech.synthesis import SpeechSynthesizer
from cgd.storage import trace
from cgd.storage.log_file import entries, logging_to
from cgd.storage.store import SqliteStore
from cgd.tools.action_log import ActionLog
from cgd.tools.attachments import Attachments
from cgd.tools.autostart import Autostart
from cgd.tools.chat_search import ChatSearch
from cgd.tools.control import ControlTools
from cgd.tools.desktop import DesktopTools
from cgd.tools.files import FileTools
from cgd.tools.gnome import Gnome
from cgd.tools.library import Library
from cgd.tools.memory import MemoryTools
from cgd.tools.notify import notify
from cgd.tools.presence import presence
from cgd.tools.recall import RecallTools
from cgd.tools.registry import ToolRegistry
from cgd.tools.sandbox import Sandbox
from cgd.tools.schedule import ScheduleTools
from cgd.tools.system import SystemTools
from cgd.tools.web import WebTools

WAIT_SECONDS = 2.0  # between two looks at whether the port is free


def prompt(name: str, /, **values: str) -> str:
    text = files("cgd").joinpath(f"prompts/{name}.md").read_text("utf-8")
    for key, value in values.items():
        text = text.replace(f"{{{key}}}", value)
    return text


def system_prompt(settings: Settings, scope: FileScope) -> str:
    return prompt(
        "system",
        name=settings.assistant_name,
        read_dirs=", ".join(map(display, outermost(scope.read_dirs))),
        write_dir=display(scope.write_dir),
        write_dirs=", ".join(map(display, outermost(scope.write_dirs))),
    )


def speech_recognizer(settings: Settings) -> SpeechRecognizer:
    folder = settings.data_dir / "models" / "whisper-large-v3-turbo"
    return SpeechRecognizer(folder, settings.speech_language)


def speech_synthesizer(settings: Settings) -> SpeechSynthesizer:
    return SpeechSynthesizer(settings.data_dir / "models" / "piper-voices")


def install_speech(settings: Settings) -> None:
    speech = speech_recognizer(settings)
    if not speech.is_installed:
        print("Das Modell für die Spracheingabe wird geladen (1,6 GB) …", flush=True)
        speech.install()
    voice = speech_synthesizer(settings)
    if not voice.is_complete:
        print("Die Stimmen zum Vorlesen werden geladen (bis zu 175 MB) …", flush=True)
        voice.install()
    print("Spracheingabe und Vorlesen sind installiert und funktionieren ohne Internet.")


def text_embedder(settings: Settings) -> LocalEmbedder:
    return LocalEmbedder(settings.data_dir / "models" / "multilingual-e5-small")


def install_search(settings: Settings) -> None:
    model = text_embedder(settings)
    if not model.is_installed:
        print("Das Modell für die Suche nach Bedeutung wird geladen (135 MB) …", flush=True)
        model.install()
    print("Die Suche nach Bedeutung ist installiert und funktioniert ohne Internet.")


def serve(
    settings: Settings,
    *,
    open_browser: bool = False,
    stop_with_parent: bool = False,
    when_free: bool = False,
) -> None:
    """Run the service until it is interrupted. With `when_free`, first wait for another one
    to end, for example the one that belongs to an open window."""
    while True:
        try:
            listener = _listen(settings.port)
            break
        except ServiceError:
            if not when_free:
                raise
            time.sleep(WAIT_SECONDS)
    with logging_to(settings.data_dir / "logs"):
        _serve(settings, listener, open_browser=open_browser, stop_with_parent=stop_with_parent)


def _serve(
    settings: Settings, listener: socket.socket, *, open_browser: bool, stop_with_parent: bool
) -> None:
    store = SqliteStore(settings.data_dir)
    try:
        model = OllamaModel(settings)
        try:
            settings.write_dir.expanduser().mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise ServiceError(f"Kein Zugriff auf {settings.write_dir}: {e.strerror}") from e
        scope = FileScope(
            settings.read_dirs, settings.write_dir, settings.data_dir, settings.write_dirs
        )
        memory = MemoryTools(store)
        schedule = ScheduleTools(store)
        plugins = Plugins(settings.data_dir / "plugins.json")
        actions = ActionLog(settings.data_dir / "actions.jsonl")
        control = ControlTools(
            Gnome(settings.data_dir / "control-token"), plugins, actions, settings.control_pause_s
        )
        embedder = text_embedder(settings)
        library = Library(
            store, embedder, scope, lambda: plugins.is_on(RECALL) and plugins.is_on("files")
        )
        plugins.on_change(library.changed)
        volatile = _volatile_dir()
        orchestrator = Orchestrator(
            ModelGateway(model, settings),
            store,
            settings,
            system_prompt(settings, scope),
            prompt("summarise"),
            ToolRegistry(
                FileTools(scope, settings.data_dir / "undo", volatile_dir=volatile),
                WebTools(settings.searxng_url),
                Sandbox(scope, settings.data_dir / "runs"),
                DesktopTools(scope),
                memory,
                SystemTools(scope),
                control,
                RecallTools(store, embedder, scope),
                schedule,
            ),
            AssistantPolicy(scope, plugins),
            store,
            plugins,
            actions,
        )
        auth = Auth(load_or_create_token(settings.data_dir / "token"), settings.port)
        app = create_app(
            settings,
            orchestrator,
            auth,
            model.gpu_share,
            Attachments(scope),
            speech_recognizer(settings),
            speech_synthesizer(settings),
            memory,
            plugins,
            control,
            actions,
            model.prepare,
            library,
            ChatSearch(store, embedder),
            schedule,
            Scheduler(orchestrator, schedule, actions, notify, presence),
            Autostart(),
        )
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3)
        )
        if open_browser:
            # The socket already accepts connections, so the browser cannot be too early.
            url = f"http://localhost:{settings.port}/login?code={auth.new_code()}"
            print(f"{settings.assistant_name} läuft auf http://localhost:{settings.port}")
            print("Beenden mit Strg+C", flush=True)
            _browse(url)
        if stop_with_parent:
            threading.Thread(target=_stop_at_end_of_input, args=(server,), daemon=True).start()
        telemetry.note(
            "service.start", model=settings.model, context_tokens=settings.context_tokens
        )
        server.run(sockets=[listener])
        telemetry.note("service.stop")
    except KeyboardInterrupt:
        pass
    finally:
        _volatile_dir()  # empties it
        store.close()
        listener.close()


def _volatile_dir() -> Path | None:
    """An empty folder in memory for backups of sensitive files, which must not reach the disk."""
    if not (runtime := os.environ.get("XDG_RUNTIME_DIR")):
        return None
    folder = Path(runtime) / "cgd-undo"
    shutil.rmtree(folder, ignore_errors=True)
    return folder


def _listen(port: int) -> socket.socket:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        listener.bind(("127.0.0.1", port))
        listener.listen()
    except OSError as e:
        listener.close()
        raise ServiceError(
            f"Port {port} ist nicht verfügbar ({e.strerror}). Mit CGD_PORT wählst du einen anderen."
        ) from e
    return listener


def _browse(url: str) -> None:
    if not webbrowser.open(url):
        print(f"Öffne diesen einmal gültigen Link: {url}", flush=True)


def _stop_at_end_of_input(server: uvicorn.Server) -> None:
    """The input is a pipe from the terminal client and ends when that process ends."""
    while os.read(sys.stdin.fileno(), 1024):
        pass
    server.should_exit = True


@contextmanager
def _running_service(settings: Settings) -> Generator[Service]:
    """Use the service that is already running, or run one as long as it is needed."""
    service = Service(settings.port, settings.data_dir / "token")
    if service.is_running():
        yield service
        return
    process = subprocess.Popen(
        [sys.executable, "-P", "-m", "cgd.app", "serve", "--stop-with-parent"],
        stdin=subprocess.PIPE,
        start_new_session=True,  # Ctrl+C in the terminal must not reach the service.
    )
    try:
        deadline = time.monotonic() + 20
        while not service.is_running():
            # The service in the background may have been faster. It answers in a moment.
            if process.poll() is not None and not Autostart().is_on:
                raise ServiceError("Der CGD-Dienst konnte nicht starten.")
            if time.monotonic() > deadline:
                raise ServiceError("Der CGD-Dienst startet nicht rechtzeitig.")
            time.sleep(0.05)
        yield service
    finally:
        assert process.stdin
        process.stdin.close()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()


def _change_autostart(wanted: str) -> None:
    autostart = Autostart()
    match wanted:
        case "on":
            autostart.turn_on()
        case "off":
            autostart.turn_off()
        case "restart":
            autostart.restart()
        case _:
            pass
    if autostart.is_on:
        print("Der Autostart ist an: CGD läuft nach dem Anmelden im Hintergrund.")
    else:
        print("Der Autostart ist aus: CGD läuft nur, solange du es geöffnet hast.")


def _show_trace(settings: Settings, number: int | None, *, only_errors: bool) -> None:
    """Works with and without the service, as it only reads the log file."""
    found = entries(settings.data_dir / "logs")
    if only_errors:
        print(trace.errors(found))
    else:
        print(trace.overview(found) if number is None else trace.details(found, number))


def main() -> None:
    parser = argparse.ArgumentParser(prog="cgd", description="Dein persönlicher Assistent")
    commands = parser.add_subparsers(dest="command", metavar="")
    commands.add_parser("app", help="App in einem eigenen Fenster")
    commands.add_parser("chat", help="Chat im Terminal (Standard)")
    commands.add_parser("web", help="Weboberfläche starten und im Browser öffnen")
    commands.add_parser("get-speech", help="Modelle für Spracheingabe und Vorlesen laden")
    commands.add_parser("get-search", help="Modell für die Suche nach Bedeutung laden")
    traces = commands.add_parser("trace", help="zeigen, wie die letzten Antworten abliefen")
    traces.add_argument("number", nargs="?", type=int, help="Nummer einer Antwort")
    traces.add_argument("--errors", action="store_true", help="alle Fehler, nach Art")
    autostart = commands.add_parser("autostart", help="nach dem Anmelden im Hintergrund starten")
    choices = ("on", "off", "restart", "status")
    autostart.add_argument("wanted", nargs="?", choices=choices, default="status")
    background = commands.add_parser("serve", help="nur den Dienst starten")
    background.add_argument("--when-free", action="store_true", help=argparse.SUPPRESS)
    background.add_argument("--stop-with-parent", action="store_true", help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    for handler in logging.getLogger().handlers:
        # Notes are only for the log file.
        handler.addFilter(lambda record: record.name != telemetry.log.name)

    try:
        settings = Settings()
    except (ValidationError, ValueError) as e:
        sys.exit(f"Ungültige Konfiguration (CGD_*-Variablen oder {USER_CONFIG}):\n{e}")
    try:
        match arguments.command:
            case "app":
                # Loaded only here, because Qt is large and needs a graphical desktop.
                from cgd.clients.window import show

                with _running_service(settings) as service:
                    show(service)
            case "web":
                service = Service(settings.port, settings.data_dir / "token")
                if service.is_running():
                    _browse(service.login_url())
                else:
                    serve(settings, open_browser=True)
            case "trace":
                _show_trace(settings, arguments.number, only_errors=arguments.errors)
            case "get-speech":
                install_speech(settings)
            case "get-search":
                install_search(settings)
            case "serve":
                serve(
                    settings,
                    stop_with_parent=arguments.stop_with_parent,
                    when_free=arguments.when_free,
                )
            case "autostart":
                _change_autostart(arguments.wanted)
            case _:
                with _running_service(settings) as service:
                    Terminal(service).run()
    except (ServiceError, ModelError, SpeechError, StorageError, ToolError) as e:
        sys.exit(f"Fehler: {e}")


if __name__ == "__main__":
    main()
