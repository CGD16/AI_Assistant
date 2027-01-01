import readline  # noqa: F401  # pyright: ignore[reportUnusedImport]  # line editing for input()
import signal
import sys
from collections.abc import Generator
from contextlib import contextmanager
from getpass import getpass
from types import FrameType

from pydantic import SecretStr

from cgd import protocol as p
from cgd.clients.connection import Service, ServiceError, send
from cgd.domain.models import Profile, StepState, TaskState

HELP = """\
/denken <Frage>  gründlich nachdenken (deutlich langsamer)
/neu             neues Gespräch beginnen
/gespräche       letzte Gespräche anzeigen
/öffnen <Nr>     ein früheres Gespräch fortsetzen
/löschen <Nr>    ein Gespräch endgültig löschen
/gedächtnis      anzeigen, was CGD sich gemerkt hat
/geplant         Erinnerungen und geplante Aufgaben anzeigen
/vergessen <Nr>  einen Eintrag im Gedächtnis löschen
/rückgängig      letzte Änderung zurücknehmen
/web             diese Gespräche im Browser öffnen
/hilfe           diese Hilfe
/ende            beenden (auch Strg+D)
Strg+C           laufende Antwort abbrechen"""


def dim(text: str) -> str:
    return f"\033[2m{text}\033[0m" if sys.stdout.isatty() else text


def shorten(text: str, width: int = 60) -> str:
    line = " ".join(text.split())
    return line if len(line) <= width else line[: width - 1] + "…"


class Terminal:
    def __init__(self, service: Service):
        self._service = service
        self._session_id: int | None = None
        self._grant: p.GrantView | None = None

    def run(self) -> None:
        status = self._service.status()
        print(f"{status.assistant_name} ({status.model}), /hilfe zeigt die Befehle")
        if sessions := self._service.sessions():
            self._resume(sessions[0])
        while True:
            try:
                text = input("\n> ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return
            command, _, rest = text.partition(" ")
            rest = rest.strip()
            try:
                match command:
                    case "":
                        pass
                    case "/ende":
                        return
                    case "/neu":
                        self._session_id = None
                        print("Neues Gespräch.")
                    case "/gespräche":
                        self._list()
                    case "/öffnen":
                        self._open(rest)
                    case "/löschen":
                        self._delete(rest)
                    case "/gedächtnis":
                        self._show_memory()
                    case "/geplant":
                        self._show_schedule()
                    case "/vergessen":
                        self._forget(rest)
                    case "/rückgängig":
                        self._undo()
                    case "/web":
                        print(f"Einmal gültiger Link: {self._service.login_url()}")
                    case "/denken" if rest:
                        self._ask(rest, Profile.REASON)
                    case _ if command in ("/hilfe", "/denken"):
                        print(HELP)
                    case _:
                        self._ask(text, Profile.CHAT)
            except ServiceError as e:
                print(f"\nFehler: {e}")

    def _list(self) -> None:
        sessions = self._service.sessions()[:20]
        if not sessions:
            print("Noch keine Gespräche gespeichert.")
        for s in sessions:
            print(f"{s.id:>4}  {s.last_active.astimezone():%d.%m.%Y %H:%M}  {shorten(s.title)}")

    def _open(self, number: str) -> None:
        for session in self._service.sessions():
            if str(session.id) == number:
                self._resume(session)
                return
        print("Dieses Gespräch gibt es nicht. /gespräche zeigt die Nummern.")

    def _delete(self, number: str) -> None:
        session = next((s for s in self._service.sessions() if str(s.id) == number), None)
        if session is None:
            print("Welches Gespräch? /gespräche zeigt die Nummern.")
            return
        print(f"„{shorten(session.title)}“ wird endgültig gelöscht.")
        print("Dateiänderungen daraus lassen sich danach nicht mehr rückgängig machen.")
        if not _yes("Löschen?"):
            print("Nicht gelöscht.")
            return
        files = self._service.session_files(session.id)
        if files:
            print(f"Angehängte Kopien: {_printable(', '.join(files))}")
        self._service.delete_session(session.id, files=bool(files) and _yes("Auch löschen?"))
        if session.id == self._session_id:
            self._session_id = None
        print("Gelöscht.")

    def _show_memory(self) -> None:
        facts = self._service.facts()
        if not facts:
            print("Noch nichts gemerkt. Sag zum Beispiel: Merk dir, dass ich in Leipzig wohne.")
        for f in facts:
            print(f"{f.id:>4}  {f.created_at.astimezone():%d.%m.%Y}  {_printable(f.text)}")

    def _show_schedule(self) -> None:
        entries = self._service.scheduled()
        if not entries:
            print("Noch nichts geplant. Sag zum Beispiel: Erinnere mich um 18 Uhr ans Einkaufen.")
        for e in entries:
            state = " (pausiert)" if e.is_paused else "" if e.next_at else " (war fällig)"
            print(f"{e.id:>4}  {_printable(e.text)}: {e.when}{state}")

    def _forget(self, number: str) -> None:
        fact = next((f for f in self._service.facts() if str(f.id) == number), None)
        if fact is None:
            print("Welcher Eintrag? /gedächtnis zeigt die Nummern.")
            return
        print(f"„{_printable(fact.text)}“ wird endgültig gelöscht.")
        if _yes("Löschen?"):
            self._service.delete_fact(fact.id)
            print("Gelöscht.")
        else:
            print("Nicht gelöscht.")

    def _resume(self, session: p.SessionView) -> None:
        self._session_id = session.id
        print(dim(f"Gespräch wird fortgesetzt: {shorten(session.title)}"))
        with self._service.attach(session.id) as socket:
            snapshot = p.server_event.validate_json(socket.recv())
        if isinstance(snapshot, p.Snapshot) and snapshot.turns and not snapshot.turns[-1].answer:
            print(f"Unbeantwortet geblieben: {shorten(snapshot.turns[-1].question)}")

    def _show_step(self, step: p.StepView) -> None:
        state = {
            StepState.OK: "✓",
            StepState.ERROR: "✗ fehlgeschlagen:",
            StepState.DENIED: "✗ nicht ausgeführt:",
            StepState.INTERRUPTED: "✗ durch dich unterbrochen:",
        }.get(step.state)
        if state:
            print(dim(f"\n{state} {_printable(step.title)}"))
            if step.state is not StepState.OK:
                print(dim(f"  {_printable(step.result)}"))

    def _show_grant(self, grant: p.GrantView | None) -> None:
        if grant == self._grant:
            return
        self._grant = grant
        state = f"aktiv, {grant.label}" if grant else "beendet"
        print(dim(f"[Sitzungs-Freigabe für sensible Daten: {state}]"))

    def _undo(self) -> None:
        if self._session_id is None:
            print("In diesem Gespräch wurde noch nichts geändert.")
            return
        with self._service.attach(self._session_id) as socket:
            snapshot = p.server_event.validate_json(socket.recv())
            assert isinstance(snapshot, p.Snapshot)
            steps = [s for turn in snapshot.turns for s in turn.steps if s.can_undo]
            if not steps:
                print("Hier gibt es nichts rückgängig zu machen.")
                return
            send(socket, p.UndoStep(step_id=steps[-1].id))
            while True:
                match p.server_event.validate_json(socket.recv(timeout=30)):
                    case p.StepChanged(step=step) if step.id == steps[-1].id:
                        print(f"Rückgängig gemacht: {_printable(step.title)}")
                        return
                    case p.ErrorEvent(message=message):
                        print(message)
                        return
                    case _:
                        pass

    def _ask(self, text: str, profile: Profile) -> None:
        question = p.InputText.model_construct(text=text, profile=profile)
        with _interrupt_flag() as interrupted, self._service.attach(self._session_id) as socket:
            send(socket, question)
            task_id: int | None = None
            while True:
                if interrupted and task_id is not None:
                    interrupted.clear()
                    send(socket, p.CancelTask(task_id=task_id))
                try:
                    event = p.server_event.validate_json(socket.recv(timeout=0.1))
                except TimeoutError:
                    continue
                if isinstance(event, p.GrantChanged | p.Snapshot):
                    self._show_grant(event.grant)
                match event:
                    # The first snapshot answers the attach; a new session sends a second one.
                    case p.Snapshot(active=p.ActiveTask() as task) if task.question == text:
                        self._session_id, task_id = event.session_id, task.task_id
                    case p.TaskStarted():
                        task_id = event.task.task_id
                    case p.Thinking(thinking="running") if event.task_id == task_id:
                        print(dim("denkt nach ..."), flush=True)
                    case p.TextAdded() if event.task_id == task_id:
                        print(event.text, end="", flush=True)
                    case p.StepChanged(step=step) if (
                        task_id is not None and event.task_id == task_id
                    ):
                        if step.state is StepState.WAITING:
                            decision = _ask_approval(step)
                            if decision is None:
                                send(socket, p.CancelTask(task_id=event.task_id))
                            else:
                                send(socket, decision)
                        else:
                            self._show_step(step)
                    case p.TaskFinished() if event.task_id == task_id:
                        _show_end(event)
                        return
                    case p.ErrorEvent():
                        print(f"Fehler: {event.message}")
                        return
                    case _:
                        pass


def _yes(question: str) -> bool:
    try:
        return input(f"{question} [j]a, [n]ein: ").strip().lower() in ("j", "ja")
    except (KeyboardInterrupt, EOFError):
        print()
        return False


def _ask_approval(step: p.StepView) -> p.DecideApproval | None:
    """The user's decision, or None to cancel the whole answer."""
    print(f"\n{_printable(step.title)}")
    lines = step.detail.splitlines()
    for line in lines[:40]:
        print(dim(f"  │ {_printable(line)}"))
    if len(lines) > 40:
        print(dim(f"  │ … {len(lines) - 40} weitere Zeilen, vollständig auf der Webseite"))
    more = "[a]lle dieser Art in dieser Aufgabe, " if step.grantable else ""
    if step.warning:
        print(f"Achtung: {_printable(step.warning)}")
    question = f"Plugin „{step.plugin}“ einschalten?" if step.plugin else "Erlauben?"
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        while True:
            answer = input(f"{question} [j]a, {more}[n]ein: ")
            match answer.strip().lower():
                case "j" | "ja" if step.plugin:
                    return p.DecideApproval(
                        step_id=step.id, approval=step.approval, decision="enable"
                    )
                case "j" | "ja" if step.needs_secret:
                    if secret := getpass("Passwort (wird nicht angezeigt): "):
                        return p.DecideApproval(
                            step_id=step.id,
                            approval=step.approval,
                            decision="once",
                            secret=SecretStr(secret),
                        )
                case "j" | "ja":
                    return p.DecideApproval(
                        step_id=step.id, approval=step.approval, decision="once"
                    )
                case "a" | "alle" if step.grantable:
                    return p.DecideApproval(
                        step_id=step.id, approval=step.approval, decision="task"
                    )
                case "n" | "nein":
                    return p.DecideApproval(
                        step_id=step.id, approval=step.approval, decision="deny"
                    )
                case _:
                    pass
    except (KeyboardInterrupt, EOFError):
        return None
    finally:
        signal.signal(signal.SIGINT, previous)


def _printable(text: str) -> str:
    """Without control characters, which could hide or change what the terminal shows."""
    return "".join(c if c.isprintable() else " " if c == "\t" else "�" for c in text)


def _show_end(event: p.TaskFinished) -> None:
    print()
    if event.state is TaskState.CANCELLED:
        print(dim("[abgebrochen]"))
    elif event.state is TaskState.FAILED:
        print(f"Fehler: {event.notice}")
    elif event.notice:
        print(dim(f"[{event.notice}]"))
    if event.stats:
        speed = event.stats.tokens_per_second
        print(dim(f"[{event.stats.first_text_s:.1f} s bis zum Start, {speed:.0f} Tok/s]"))


@contextmanager
def _interrupt_flag() -> Generator[set[int]]:
    """Collect Ctrl+C, so that it cancels the answer instead of breaking the connection."""
    received: set[int] = set()

    def handler(number: int, _: FrameType | None) -> None:
        received.add(number)

    previous = signal.signal(signal.SIGINT, handler)
    try:
        yield received
    finally:
        signal.signal(signal.SIGINT, previous)
