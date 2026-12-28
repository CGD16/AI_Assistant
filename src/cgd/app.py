"""Composition root and terminal chat."""

import asyncio
import readline  # noqa: F401  # pyright: ignore[reportUnusedImport]  # line editing for input()
import sys
import time
from contextlib import aclosing
from importlib.resources import files

from pydantic import ValidationError

from cgd.chat import Conversation
from cgd.config import USER_CONFIG, Settings
from cgd.domain.errors import ModelError, StorageError
from cgd.domain.models import Finished, Profile, TextDelta, ThinkingDelta, ThinkingStopped
from cgd.llm.gateway import ModelGateway
from cgd.llm.ollama import OllamaModel
from cgd.storage.store import SqliteStore

HELP = """\
/denken <Frage>  gründlich nachdenken (deutlich langsamer)
/neu             neues Gespräch beginnen
/gespräche       letzte Gespräche anzeigen
/öffnen <Nr>     ein früheres Gespräch fortsetzen
/hilfe           diese Hilfe
/ende            beenden (auch Strg+D)
Strg+C           laufende Antwort abbrechen"""


def dim(text: str) -> str:
    return f"\033[2m{text}\033[0m" if sys.stdout.isatty() else text


async def answer(chat: Conversation, text: str, profile: Profile, context_tokens: int) -> None:
    start = time.monotonic()
    first: float | None = None
    thinking = False
    async with aclosing(chat.ask(text, profile)) as events:
        async for event in events:
            match event:
                case ThinkingDelta() if not thinking:
                    thinking = True
                    print(dim("denkt nach ..."), flush=True)
                case ThinkingStopped():
                    print(dim("[Denklimit erreicht, antworte jetzt direkt; Ergebnis bitte prüfen]"))
                case TextDelta(text=delta):
                    first = first or time.monotonic() - start
                    print(delta, end="", flush=True)
                case Finished() as end:
                    print()
                    if first is None:
                        print("Das Modell hat keine Antwort geliefert. Bitte formuliere es anders.")
                    elif end.reason == "length":
                        print(dim("[Antwort wegen Längenlimit abgeschnitten]"))
                    print(
                        dim(
                            f"[{first or 0:.1f} s bis zum Start, {end.tokens_per_second:.0f} Tok/s]"
                        )
                    )
                    if end.prompt_tokens + end.output_tokens > context_tokens * 0.75:
                        print("Das Gespräch wird sehr lang. Mit /neu beginnst du ein neues.")
                case _:
                    pass


def system_prompt(name: str) -> str:
    template = files("cgd").joinpath("prompts/system.md").read_text("utf-8")
    return template.replace("{name}", name)


async def warn_if_not_on_gpu(model: OllamaModel) -> None:
    share = await model.gpu_share()
    if share is not None and share < 0.999:
        print(
            f"Achtung: Nur {share:.0%} des Modells liegen auf der GPU, Antworten sind langsamer. "
            "Schließe andere GPU-Programme."
        )


def shorten(text: str, width: int = 60) -> str:
    line = " ".join(text.split())
    return line if len(line) <= width else line[: width - 1] + "…"


def list_sessions(store: SqliteStore) -> None:
    sessions = store.sessions(limit=20)
    if not sessions:
        print("Noch keine Gespräche gespeichert.")
    for s in sessions:
        print(f"{s.id:>4}  {s.last_active.astimezone():%d.%m.%Y %H:%M}  {shorten(s.title)}")


def open_session(chat: Conversation, store: SqliteStore, number: str) -> None:
    if not (number.isdecimal() and store.turns(int(number))):
        print("Dieses Gespräch gibt es nicht. /gespräche zeigt die Nummern.")
        return
    chat.open(int(number))
    show_resumed(chat)


def show_resumed(chat: Conversation) -> None:
    print(dim(f"Gespräch wird fortgesetzt: {shorten(chat.turns[0].question)}"))
    last = chat.turns[-1]
    if not last.answer:
        print(f"Unbeantwortet geblieben: {shorten(last.question)}")


def run(settings: Settings, store: SqliteStore) -> None:
    model = OllamaModel(settings)
    chat = Conversation(
        ModelGateway(model, settings), store, system_prompt(settings.assistant_name)
    )
    gpu_checked = False
    print(f"{settings.assistant_name} ({settings.model}), /hilfe zeigt die Befehle")
    if recent := store.sessions(limit=1):
        chat.open(recent[0].id)
        show_resumed(chat)
    with asyncio.Runner() as runner:
        try:
            while True:
                try:
                    text = input("\n> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    return
                profile = Profile.CHAT
                command, _, rest = text.partition(" ")
                if command == "/denken" and rest.strip():
                    text, profile = rest.strip(), Profile.REASON
                elif command == "/ende":
                    return
                elif command == "/neu":
                    chat.start_new()
                    print("Neues Gespräch.")
                    continue
                elif command == "/gespräche":
                    list_sessions(store)
                    continue
                elif command == "/öffnen":
                    open_session(chat, store, rest.strip())
                    continue
                elif command in ("/hilfe", "/denken"):
                    print(HELP)
                    continue
                elif not text:
                    continue
                try:
                    runner.run(answer(chat, text, profile, settings.context_tokens))
                    if not gpu_checked:
                        runner.run(warn_if_not_on_gpu(model))
                        gpu_checked = True
                except KeyboardInterrupt:
                    print(dim("\n[abgebrochen]"))
                except (ModelError, StorageError) as e:
                    print(f"\nFehler: {e}")
        finally:
            runner.run(model.aclose())


def main() -> None:
    try:
        settings = Settings()
    except (ValidationError, ValueError) as e:
        sys.exit(f"Ungültige Konfiguration (CGD_*-Variablen oder {USER_CONFIG}):\n{e}")
    try:
        store = SqliteStore(settings.data_dir)
        try:
            run(settings, store)
        finally:
            store.close()
    except StorageError as e:
        sys.exit(f"Fehler: {e}")
