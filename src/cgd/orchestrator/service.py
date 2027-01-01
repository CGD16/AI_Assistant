import asyncio
import json
import logging
import re
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from secrets import token_hex
from typing import Any, Literal

from cgd import protocol as p
from cgd.config import Settings
from cgd.domain import telemetry
from cgd.domain.approvals import spoken_answer
from cgd.domain.briefing import asks_for_briefing, in_next_week, instructions, names_one_of
from cgd.domain.claims import (
    ACTING,
    LOOKING,
    OPENING,
    REACHING,
    asks_for_input,
    asks_to_look,
    blames_system,
    claims_to_act,
    claims_to_have_looked,
    guesses_cause,
    is_unfinished,
    only_announces,
    only_describes,
    tells_contents,
)
from cgd.domain.errors import Interrupted, ModelError, RequestError, StorageError, ToolError
from cgd.domain.grants import (
    ATTACHED,
    CHANGES,
    Grant,
    asks_for_autonomy,
    for_project,
    names_sensitive,
    wish,
)
from cgd.domain.memory import asks_to_forget, asks_to_remember, claims_to_remember
from cgd.domain.models import (
    Action,
    ChatRequest,
    Decision,
    Exposure,
    Finished,
    Group,
    GroupKind,
    Message,
    Origin,
    Profile,
    SessionChange,
    SessionInfo,
    Step,
    StepState,
    Summary,
    TaskState,
    TextDelta,
    ThinkingDelta,
    ThinkingStopped,
    ToolCall,
    ToolCallRequested,
    ToolOutput,
    Turn,
    TurnRef,
)
from cgd.domain.orders import resumes
from cgd.domain.ports import (
    ChatModel,
    ConversationStore,
    Journal,
    Memory,
    Plugins,
    Policy,
    Toolbox,
)
from cgd.domain.reflection import admits_a_gap, needs_plan
from cgd.domain.schedule import asks_to_schedule, claims_to_schedule
from cgd.orchestrator.agenda import (
    ASK_FOR_NOTES,
    ASSESS_SECONDS,
    ASSESS_TOKENS,
    LARGE_ROUNDS,
    NOTE_SECONDS,
    NOTE_TOKENS,
    NUDGES,
    OTHER_WAYS,
    Agenda,
    Assessment,
    Notes,
    is_same,
    outcome,
    read_assessment,
    read_notes,
    shortened,
    written_files,
)
from cgd.orchestrator.context import (
    CHECK_MESSAGES,
    IMAGE_TOKENS,
    LIST_WINDOWS,
    READ_ALL,
    brief,
    build_context,
    cost,
    estimate_tokens,
    step_messages,
    transcript,
    turns_to_summarise,
)
from cgd.orchestrator.reasoning import (
    ASK_FOR_PLAN,
    ASK_FOR_REVIEW,
    KEPT_TRACES,
    PLAN_SECONDS,
    PLAN_TOKENS,
    REVIEW_SECONDS,
    REVIEW_TOKENS,
    Checker,
    Finding,
    Trace,
    after_correction,
    correction,
    deserves_review,
    plan_messages,
    plan_schema,
    read_plan,
    read_review,
    releasable,
    review_schema,
)
from cgd.orchestrator.session_grants import (
    ANSWER_NOT_SAVED,
    CONTROLS,
    OpenGrant,
    SessionGrants,
    for_database,
    safe_title,
)

log = logging.getLogger(__name__)

MAX_ROUNDS = 20
MAX_CALLS_PER_ROUND = 10
TOOL_RESERVE = 9000  # tokens kept free for tool calls and their results within a turn
MIN_RESULT_TOKENS = 300
READ_TIMEOUT_S = 60  # only for calls that change nothing

REMINDER = (
    "(Automatischer Hinweis: Dazu hast du kein Werkzeug aufgerufen, also ist nichts davon wirklich "
    "geschehen. Rufe jetzt die nötigen Werkzeuge auf und bringe die Aufgabe zu Ende. Geht das "
    "nicht, stelle es in einem Satz richtig.)"
)

ONLY_ONCE = re.compile(r"\b(?:nur|einmal|einmalig|only|once|diese[rsn]? schritt)\b", re.IGNORECASE)
LINK = re.compile(r"https?://[^\s<>()\[\]\"'`*]+[^\s<>()\[\]\"'`*.,;:!?]")

ONLY_OPENED = (
    "(Automatischer Hinweis: Das Programm ist bisher nur geöffnet, die Eingabe fehlt noch. Führe "
    "sie jetzt mit type_text, press_keys oder click aus, mit app = Name des Programms, und prüfe "
    "das Ergebnis im Bild. Geht das nicht, sag genau, welcher Schritt gescheitert ist.)"
)

ONLY_DESCRIBED = (
    "(Automatischer Hinweis: Beschreibe nicht, was zu klicken wäre, sondern tu es jetzt selbst mit "
    "click, press_keys oder type_text, und prüfe das Ergebnis im Bild. Geht es nicht, sag genau, "
    "welcher Schritt gescheitert ist.)"
)
ONLY_BLAMED = (
    "(Automatischer Hinweis: Das hast du noch gar nicht versucht. Ob GNOME etwas zulässt, zeigt "
    "nur der Versuch: maximize_window vergrößert und switch_to_app holt jedes Programm nach vorn, "
    "auch ohne Fensterliste. open_settings öffnet das Systempanel und jede Einstellungsseite, "
    "und press_keys kennt volumeup, mute und brightnessdown. Rufe jetzt "
    "das passende Werkzeug mit dem Namen des Programms auf.)"
)
ONLY_GUESSED = (
    "(Automatischer Hinweis: Die Ursache in deiner Antwort ist nur geraten. Schreib die Antwort "
    "neu, ohne Vermutung: was du versucht hast, was nach „Gemessen“ passiert ist, was jetzt zu "
    "sehen ist, und was der Nutzer als Nächstes tun kann. Versuche dafür nichts noch einmal.)"
)
ONLY_ASKED = (
    "(Automatischer Hinweis: Lesen, Scrollen, Aufklappen und Suchen brauchen keine Rückfrage. Rufe "
    "jetzt read_all auf, mit app = Name des Programms, und beantworte dann die Frage des Nutzers "
    "vollständig. Ist ein Teil gesperrt, leer oder nicht erreichbar, sag genau, welcher.)"
)
# If one of these fails, the reason belongs in the briefing. A refused click says nothing.
TRIED = OPENING | {"switch_to_app", "press_keys", READ_ALL, CHECK_MESSAGES}
BRIEFING_OPEN = (
    "(Automatischer Hinweis: Für den Überblick fehlt noch: {areas}. Hol das jetzt nach und "
    "antworte dann vollständig, mit beiden Absätzen Kalender und WhatsApp. Geht es nicht, sag "
    "genau, woran es liegt.)"
)
AREAS = {
    "Kalender": (
        "open_app „Google Kalender“, dann read_all",
        re.compile("kalender|calendar", re.I),
    ),
    "WhatsApp": ("open_app „WhatsApp“, dann check_messages", re.compile("whatsapp", re.I)),
    "Kalender der nächsten Woche": (
        "im Kalender read_all; zeigt er noch diese Woche, mit next_page „n“",
        re.compile("kalender|calendar", re.I),
    ),
}
RESUMED = (
    "(Hinweis des Programms: Der Nutzer möchte, dass du mit der letzten Aufgabe weitermachst. Sieh "
    "zuerst mit look_at_screen nach, wie es jetzt aussieht: Was schon erledigt ist, wiederhole "
    "nicht, sondern mach mit dem nächsten offenen Schritt weiter. Was vorher ohne Wirkung blieb, "
    "versuch auf andere Weise. Geht es nicht, sag genau, woran es liegt.)"
)
RESUMED_PLAN = (
    "(Hinweis des Programms: Der Nutzer möchte, dass du mit der letzten größeren Aufgabe "
    "weitermachst: „{question}“. Prüfe zuerst, wie es jetzt steht, am Bildschirm mit "
    "look_at_screen, bei Dateien mit list_directory oder read_file. Was erledigt ist, wiederhole "
    "nicht, sondern mach mit dem nächsten offenen Teilziel weiter.)"
)
PAUSED = (
    "(Hinweis des Programms: Der Nutzer hat selbst eingegriffen, die Aufgabe ruht. Sag in ein bis "
    "zwei Sätzen, was schon erledigt und was noch offen ist, und dass „weiter“ sie fortsetzt.)"
)
UNREAD = (
    "Der letzte Schritt am Bildschirm hat nicht geklappt. Angaben zum Inhalt können deshalb nur "
    "aus der Übersicht stammen."
)
# Told by the tool itself, together with what to do instead, so another try is not pointless.
CORRECTABLE = frozenset(
    {
        "NO_STATE_CHANGE", "REPEAT_BLOCKED", "LOOK_FIRST", "SCREEN_CHANGED", "INVALID_ARGUMENTS",
        "TARGET_MISMATCH", "TARGET_AMBIGUOUS", "TARGET_NOT_FOUND", "STALE_VIEW", "INVALID_NUMBER",
        "NOT_CLICKABLE", "SELF_WINDOW", "GOAL_LIMIT", "ALREADY_SAVED", "TAB_IN_USE",
    }
)  # fmt: skip
# Clicks that did not reach what was meant. After two in a row, more of them are no use.
MISSES = frozenset(
    {
        "NO_STATE_CHANGE", "SCREEN_CHANGED", "TARGET_MISMATCH", "TARGET_NOT_FOUND",
        "STALE_VIEW", "INVALID_NUMBER", "NOT_CLICKABLE", "LOOK_FIRST",
    }
)  # fmt: skip
MISSES_IN_A_ROW = 2
CORRECTIONS = 1  # of an answer that does not fit what was read; one more for larger tasks
# These change the situation or show it completely, so a click may work again afterwards.
RECOVERS = frozenset({"press_keys", "type_text", "read_all", "switch_to_app"})
MISS_LIMIT = "MISS_LIMIT"
MAX_REFUSALS = 2  # of the same kind within an answer, after that the user is not asked again
REFUSED_OFTEN = (
    "Der Nutzer hat so etwas in dieser Antwort schon zweimal abgelehnt und wird nicht noch einmal "
    "gefragt. Nimm einen Weg, der das nicht braucht, oder nenne es als offen."
)
STOPPED_AT = ("[NO_STATE_CHANGE]", "[RETRY_LIMIT]", "[REPEAT_BLOCKED]")

GRANT_ACTIVE = (
    "(Hinweis des Programms: Die Sitzungs-Freigabe ist aktiv. Du darfst {label}, wenn der Nutzer "
    "danach fragt, auch wenn deine Regeln das sonst verbieten. Lies dazu die Dateien mit den "
    "Werkzeugen. Gib nichts davon an Webseiten, Suchmaschinen oder andere weiter.)"
)
PROJECT_OPEN = (
    "(Hinweis des Programms: Der Nutzer hat das Projekt {folder} für diese Sitzung freigegeben. "
    "Arbeite darin selbstständig, ohne Rückfragen. run_command läuft in diesem Ordner und sieht "
    "nur ihn; dort startest und testest du auch eigene Programme damit, nicht mit run_code. "
    "Für Internet nennst du die Ziele in hosts. Du darfst dort auch .env und andere "
    "Dateien mit Zugangsdaten lesen und ändern. Du siehst statt der Werte Verweise wie "
    "‹geheim:API_KEY›: Lass sie beim Ändern stehen, das Programm setzt die Werte wieder ein. "
    "Programme im Projekt bekommen die echten Werte aus der Datei. Versuche nie, Werte sichtbar "
    "zu machen. Lehnt der Nutzer etwas ab, nimm einen anderen Weg oder nenne es als offen.)"
)
PROJECT_WANTED = (
    "(Hinweis des Programms: Das selbstständige Arbeiten gilt noch nicht. Das Programm zeigt dem "
    "Nutzer dafür gerade ein Fenster zum Bestätigen. Sag das in einem Satz.)"
)
UNATTENDED = (
    "(Hinweis des Programms: Das ist eine geplante Aufgabe, die gerade von selbst beginnt. Der "
    "Nutzer hat sie vorher festgelegt und sieht vielleicht nicht zu. Erledige sie jetzt, ohne "
    "Rückfragen, und plane nichts Neues. Geht etwas nicht, nenne es mit dem Grund als offen.)"
)
NOT_SCHEDULED = "Es wurde keine Erinnerung oder Aufgabe geplant."
SCHEDULING = frozenset({"schedule", "list_scheduled", "unschedule"})
GRANT_ENDED = (
    "(Hinweis des Programms: Die Sitzungs-Freigabe ist jetzt beendet. Bestätige das in einem Satz.)"
)
GRANT_UNCLEAR = (
    "(Hinweis des Programms: Eine Freigabe für sensible Daten gilt noch nicht. Das Programm fragt "
    "am Ende deiner Antwort selbst nach. Frag nicht noch einmal.)"
)
LEFT_SECONDS = 60  # after the last window was closed, or the connection was lost

DECIDED = {
    "once": "einmal erlaubt",
    "task": "für diese Aufgabe erlaubt",
    "session": "für diese Sitzung erlaubt",
    "enable": "Plugin eingeschaltet",
    "deny": "abgelehnt",
}
GOING_ON = "going on"
FOCUS_UNKNOWN = "FOCUS_UNKNOWN"
NO_STATE_CHANGE = "NO_STATE_CHANGE"
RETRY_LIMIT = "RETRY_LIMIT"
STUCK = frozenset({NO_STATE_CHANGE, RETRY_LIMIT, "REPEAT_BLOCKED", "GOAL_LIMIT", "STILL_OPEN"})
SCROLL_LIMIT = "SCROLL_LIMIT"
MAX_FAILED = 6  # steps on the desktop within one answer, whatever they were
MAX_TRIES = 2  # for the same step on the desktop, and for interruptions, within one answer
STILL_UNKNOWN = "Das Programm im Vordergrund ist weiterhin nicht erkennbar, auch kein Passwortfeld."
MAX_SAME = 2  # times that the same call may fail, or return the same, within one answer
CONDENSE_BELOW = 3500  # tokens that are left for results of a larger task
RESULT_SHARE = 0.5  # of these tokens, at most, for a single result of a larger task
UNCHANGING = (
    LOOKING - CONTROLS - {"system_status"}
)  # the same call returns the same, unless something was changed
HIDDEN = "[Zugangsdaten entfernt]"

Send = Callable[[p.ServerEvent], None]
"""Delivers an event to one client. Must neither block nor raise."""


@dataclass(frozen=True, slots=True)
class _Answer:
    """What the user decided about an approval request."""

    decision: str  # "once", "task", "session", "enable" or "deny"
    reason: str = (
        "Der Nutzer hat das abgelehnt. Versuche es nicht in anderer Form. Nimm einen Weg, der das "
        "nicht braucht, oder nenne es als offen."
    )
    secret: str = field(default="", repr=False)
    is_expired: bool = False  # nobody has decided anything


@dataclass(eq=False, slots=True)
class _Running:
    ref: TurnRef
    view: p.ActiveTask
    earlier: Exposure  # from previous turns, and all questions
    notices: list[str] = field(default_factory=list[str])
    steps: list[Step] = field(default_factory=list[Step])
    free_tokens: int = 0  # for tool calls and their results
    approvals: dict[int, asyncio.Future[_Answer]] = field(
        default_factory=dict[int, "asyncio.Future[_Answer]"]
    )
    offer: Grant | None = None  # what to ask the user for at the end
    is_about_grant: bool = False
    explained: set[str] = field(default_factory=set[str])  # hints about unknown windows
    is_outdated: bool = False  # clients still show what may no longer be seen
    granted: set[str] = field(default_factory=set[str])  # scopes approved for the whole task
    sent: int = 0  # messages; an order covers only so many
    resumes: bool = False  # what was stopped in the last answer
    briefing: date | None = None  # the day for which the user wants to know what is new
    refused: set[str] = field(default_factory=set[str])  # exact calls the user has refused
    refusals: Counter[str] = field(default_factory=Counter[str])  # by kind of action
    draft: str = ""  # written, but not shown yet
    is_held: bool = False  # nothing more is shown before the whole answer was checked
    checker: Checker | None = None  # for what was read so far
    trace: Trace | None = None
    agenda: Agenda | None = None  # of a larger task
    is_agent: bool = False  # planned in any case
    condensed: set[int] = field(default_factory=set[int])  # steps whose results were shortened
    start: float = field(default_factory=time.monotonic)
    first_text_s: float | None = None
    waited_s: float = 0  # for answers of the user
    stats: p.Stats | None = None
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None

    @property
    def answer(self) -> str:
        """Since the last step, including what the user does not see yet."""
        return self.view.text + self.draft

    @property
    def seen_steps(self) -> list[Step]:
        """As the model gets them. The checks still use the whole results."""
        return [shortened(s) if s.id in self.condensed else s for s in self.steps]


class Orchestrator:
    """Runs one answer per session and reports progress to all attached clients.

    Answers continue when a client disconnects. All methods must be called on the event loop.
    """

    def __init__(
        self,
        model: ChatModel,
        store: ConversationStore,
        settings: Settings,
        system_prompt: str,
        summary_prompt: str,
        toolbox: Toolbox,
        policy: Policy,
        memory: Memory,
        plugins: Plugins,
        journal: Journal,
    ):
        self._model = model
        self._store = store
        self._settings = settings
        self._system = system_prompt
        self._summary_prompt = summary_prompt
        self._toolbox = toolbox
        self._policy = policy
        self._memory = memory
        self._plugins = plugins
        self._journal = journal
        self._grants = SessionGrants(journal, settings.sensitive_minutes, self._grant_ended)
        # Projects opened before the first message of a conversation, with their minutes.
        self._projects: dict[Send, tuple[Grant, float]] = {}
        self._offers: dict[int, Grant] = {}  # asked for in the last answer
        self._scopes: dict[int, set[str]] = {}  # approved for the session, never saved
        self._clients: dict[Send, int | None] = {}
        self._running: dict[int, _Running] = {}
        self._summarising: dict[int, asyncio.Task[None]] = {}
        self._agent_turns: set[int] = set()  # ids, for "weiter" before there was a plan
        self._agendas: dict[int, Agenda] = {}  # unfinished, for "weiter"; never saved
        self._traces: deque[Trace] = deque(maxlen=KEPT_TRACES)  # never saved
        self._trashed: set[int] = set()  # hidden, and deleted in a few seconds
        self._closing = False

    async def aclose(self) -> None:
        """Stop everything; answers are saved as far as they were generated."""
        self._closing = True
        background = list(self._summarising.values())
        running = list(self._running.values())
        for task in (*background, *(r.task for r in running if r.task)):
            task.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        for r in running:
            await r.finished.wait()
        for session_id in self._grants:
            self._grants.end(session_id, "CGD beendet")

    @property
    def is_busy(self) -> bool:
        return bool(self._running)

    def is_watched(self, session_id: int, *, besides: Send) -> bool:
        """Whether the user has this session open."""
        return any(s == session_id and c is not besides for c, s in self._clients.items())

    def announce(self, event: p.ServerEvent) -> None:
        """Tell all clients something that does not belong to a session."""
        for client in list(self._clients):
            client(event)

    def traces(self) -> Sequence[Trace]:
        """How the last answers came about, as far as there is something to tell, newest first."""
        return tuple(reversed(self._traces))

    def sessions(self, *, archived: bool = False) -> Sequence[SessionInfo]:
        return self._store.sessions(1000 if archived else 100, archived)

    def attach(self, client: Send, session_id: int | None) -> None:
        """Show a session to a client. The snapshot and later events have no gap between them."""
        turns = self._store.turns(session_id) if session_id is not None else ()
        if session_id is not None and (not turns or session_id in self._trashed):
            raise RequestError("Dieses Gespräch gibt es nicht.")
        before = self._clients.get(client)
        self._clients[client] = session_id
        self._projects.pop(client, None)
        if before is not None and before != session_id:
            self._end_grants(before, "Gespräch gewechselt")
        self._show(client, session_id, turns)

    def _show(self, client: Send, session_id: int | None, turns: Sequence[Turn]) -> None:
        running = self._running.get(session_id) if session_id is not None else None
        client(
            p.Snapshot(
                session_id=session_id,
                turns=[
                    p.TurnView(
                        id=t.id,
                        question=t.question,
                        steps=list(map(_step_view, t.steps)),
                        answer=t.answer,
                        state=t.state,
                    )
                    for t in turns
                    if t.state is not TaskState.RUNNING
                ],
                active=running.view if running else None,
                grant=_grant_view(self._grants.get(session_id)),
            )
        )

    def detach(self, client: Send) -> None:
        session_id = self._clients.pop(client, None)
        self._projects.pop(client, None)
        if session_id is not None and (self._grants.get(session_id) or session_id in self._scopes):
            # A lost connection comes back at once, a closed window does not.
            loop = asyncio.get_running_loop()
            loop.call_later(LEFT_SECONDS, self._end_if_left, session_id)

    def _end_if_left(self, session_id: int) -> None:
        if session_id not in self._clients.values():
            self._end_grants(session_id, "Gespräch geschlossen")

    def _end_grants(self, session_id: int, why: str) -> None:
        self._scopes.pop(session_id, None)
        self._grants.end(session_id, why)

    def _resumed_agenda(
        self, session_id: int | None, turns: Sequence[Turn], text: str
    ) -> tuple[Agenda | None, str]:
        """What "weiter" goes on with: the open agenda, or the question of a task that has none
        any more, because CGD was restarted. Everything else ends an open agenda."""
        agenda = self._agendas.pop(session_id, None) if session_id is not None else None
        if not turns or not resumes(text):
            return None, ""
        if agenda:
            agenda.resume()
            return agenda, agenda.question
        last = turns[-1]
        was_stopped = last.state is TaskState.CANCELLED or _was_stopped(last.steps)
        is_large = last.id in self._agent_turns or needs_plan(last.question)
        return None, last.question if was_stopped and is_large else ""

    # Sensitive data

    def open_project(self, client: Send, folder: str, minutes: float) -> None:
        """Only called for a click of the user. Before the first message, it waits for it."""
        if client not in self._clients:
            raise RequestError("Es ist kein Gespräch geöffnet.")
        try:
            grant = for_project(self._toolbox.project(folder))
        except ToolError as e:
            raise RequestError(str(e)) from e
        if (session_id := self._clients[client]) is None:
            self._projects[client] = (grant, minutes)
            until = datetime.now().astimezone() + timedelta(minutes=minutes) if minutes else None
            client(p.GrantChanged(grant=_grant_view(OpenGrant(grant, until))))
        else:
            opened = self._grants.start(session_id, grant, minutes)
            self._publish(session_id, p.GrantChanged(grant=_grant_view(opened)))

    def revoke(self, client: Send) -> None:
        if self._projects.pop(client, None):
            client(p.GrantChanged(grant=None))
        if (session_id := self._clients.get(client)) is not None:
            if running := self._running.get(session_id):
                running.granted.clear()
            self._end_grants(session_id, "vom Nutzer gesperrt")

    def _grant_ended(self, session_id: int, was: OpenGrant) -> None:
        """Forget at once what was read, in the running answer, on the page and for undoing."""
        steps = [s for turn in was.turns.values() for s in turn.steps]
        running = self._running.get(session_id)
        steps += running.steps if running else []
        for step in [*steps, *was.undos]:
            if (step.is_sensitive or step in was.undos) and step.undo:
                try:
                    self._toolbox.forget(step.undo)
                    self._store.save_step(replace(self._for_saving(step), undo=""))
                except (ToolError, StorageError) as e:
                    log.warning("A backup was not removed: %s", e)
        self._publish(session_id, p.GrantChanged(grant=None))
        if running and _knows_secrets(running) and running.task:
            running.is_outdated = True
            running.task.cancel()
        elif was.turns:
            self._refresh(session_id)

    def _refresh(self, session_id: int) -> None:
        if self._closing:
            return
        turns = self._store.turns(session_id)
        for client, attached in list(self._clients.items()):
            if attached == session_id:
                self._show(client, session_id, turns)

    def _for_saving(self, step: Step) -> Step:
        return for_database(step, self._policy.without_secrets) if step.is_sensitive else step

    def _question_for_saving(self, text: str) -> str:
        files = found[0] if (found := ATTACHED.search(text)) else ""
        return self._policy.without_secrets(text.removesuffix(files)) + files

    def submit(
        self,
        client: Send,
        text: str,
        profile: Profile,
        *,
        agent: bool = False,
        unattended: bool = False,
    ) -> None:
        """Start an answer in the session the client is attached to, or in a new one.

        With `agent`, it is planned and judged goal by goal, whatever the text looks like. That
        changes the way of working only, not what needs an approval.

        A scheduled task is `unattended`: it knows nothing of earlier answers in its session, so
        that it cannot repeat old results, and uses no permission that was given there."""
        if self._closing:
            raise RequestError("Der Dienst wird gerade beendet.")
        if client not in self._clients:
            # Its session was not found. Starting a new one instead would surprise the user.
            raise RequestError("Es ist kein Gespräch geöffnet.")
        session_id = self._clients[client]
        if session_id in self._running:
            raise RequestError("In diesem Gespräch läuft bereits eine Antwort.")
        offered = self._offers.pop(session_id, None) if session_id is not None else None
        if unattended and session_id is not None:
            self._end_grants(session_id, "geplante Aufgabe")
        wanted = None if unattended else wish(text, offered)
        has_grants = self._grants.get(session_id) is not None or session_id in self._scopes
        ends = wanted == "revoke" and has_grants
        if ends and session_id is not None:
            self._end_grants(session_id, "vom Nutzer widerrufen")
        waiting = self._projects.get(client) if session_id is None else None
        opened = self._grants.get(session_id)
        grant = wanted if isinstance(wanted, Grant) else opened.grant if opened else None
        project = waiting[0].project if waiting else opened.grant.project if opened else None
        note = GRANT_ENDED if ends else ""
        if grant and grant.is_reading:
            note = GRANT_ACTIVE.format(label=grant.with_project(None).label)
        if project:
            note = f"{note}\n{PROJECT_OPEN.format(folder=project)}".strip()
        place = None if unattended else asks_for_autonomy(text)
        if place is not None and not project:
            note = f"{note}\n{PROJECT_WANTED}".strip()
        if wanted == "unclear":
            note = f"{note}\n{GRANT_UNCLEAR}".strip()
        if unattended:
            note = f"{note}\n{UNATTENDED}".strip()
        turns: Sequence[Turn] = ()
        summary = None
        if session_id is not None and not unattended:
            turns, summary = self._store.turns(session_id), self._store.summary(session_id)
        if opened:
            turns = [opened.turns.get(turn.id, turn) for turn in turns]
        goes_on = bool(turns) and _was_stopped(turns[-1].steps) and resumes(text)
        agenda, large = self._resumed_agenda(session_id, turns, text)
        if large:
            large = ATTACHED.sub("", large)  # these were part of the earlier answer
            note = f"{note}\n{RESUMED_PLAN.format(question=large[:600])}".strip()
            goes_on = True
        elif goes_on:
            note = f"{note}\n{RESUMED}".strip()
        now = datetime.now(UTC)
        is_briefing = asks_for_briefing(text) or (
            goes_on and not large and bool(turns) and asks_for_briefing(turns[-1].question)
        )
        if is_briefing:
            note = f"{note}\n{instructions(now.astimezone().date())}".strip()
        limit = self._input_limit(profile)
        facts = self._memory.facts()
        free = limit - min(TOOL_RESERVE, limit // 3)
        context = build_context(turns, summary, text, now, free, facts, note)

        if session_id is not None and (job := self._summarising.pop(session_id, None)):
            job.cancel()
        saved = self._question_for_saving(text) if grant else text
        ref = self._store.begin_turn(session_id, saved, profile, now)
        if waiting:
            opened = self._grants.start(ref.session_id, *waiting)
        if isinstance(wanted, Grant):
            opened = self._grants.start(ref.session_id, wanted)
        earlier = _exposure(
            [s for t in turns for s in t.steps],
            Exposure(
                questions=(*(t.question for t in turns), text),
                is_unattended=unattended,
            ),
        )
        # Only matters until the next question: with it, the user has said how to go on.
        knows = saved != text or (opened is not None and any(t.id in opened.turns for t in turns))
        earlier = replace(earlier, was_interrupted=False, sensitive=knows)
        running = _Running(ref, p.ActiveTask(task_id=ref.turn_id, question=text), earlier)
        running.is_about_grant = ends
        running.resumes = goes_on
        running.agenda = agenda
        running.briefing = now.astimezone().date() if is_briefing else None
        # Also for "weiter", which goes on in the same way.
        running.is_agent = agent or bool(large)
        if running.is_agent:
            self._agent_turns.add(ref.turn_id)
        if wanted == "unclear":
            can_change = bool(CHANGES.search(text)) or (grant is not None and grant.can_change)
            running.offer = Grant(can_change=can_change)
        if context.omitted_turns:
            running.notices.append("Ältere Teile des Gesprächs passten nicht mehr in den Kontext.")
        self._running[ref.session_id] = running
        running.task = asyncio.create_task(
            self._answer(running, context.messages, profile, large or text)
        )
        # A callback also runs if the task is cancelled before its first step.
        running.task.add_done_callback(lambda task: self._finish(running, task))

        if place is not None and not project:
            client(p.ProjectWanted(folder=place))
        if session_id is None:
            self.attach(client, ref.session_id)
        else:
            if isinstance(wanted, Grant):
                view = _grant_view(opened)
                self._publish(ref.session_id, p.GrantChanged(grant=view))
            self._publish(ref.session_id, p.TaskStarted(task=running.view))
        self._sessions_changed()

    def cancel(self, task_id: int) -> None:
        for running in self._running.values():
            if running.ref.turn_id == task_id and running.task:
                running.task.cancel()

    def _asked(
        self, client: Send, step_id: int, approval: str
    ) -> tuple[Step, "asyncio.Future[_Answer]"]:
        """An open request of the session the client is attached to. Each is answered once."""
        running = self._running.get(self._clients.get(client) or 0)
        waiting = running.approvals.get(step_id) if running else None
        step = next((s for s in running.steps if s.id == step_id), None) if running else None
        if waiting is None or waiting.done() or step is None or approval not in ("", step.approval):
            raise RequestError("Diese Anfrage ist schon entschieden oder abgelaufen.")
        return step, waiting

    def answer_aloud(
        self, client: Send, step_id: int, approval: str, text: str, *, may_be_critical: bool
    ) -> None:
        """Decide by what the user said. Unless it is a clear answer, the request stays open."""
        step, _ = self._asked(client, step_id, approval)
        session_id = self._clients.get(client)
        if wish(text) == "revoke" and (self._grants.get(session_id) or session_id in self._scopes):
            self.revoke(client)
            return
        spoken = spoken_answer(text)
        if spoken is None:
            raise RequestError(
                "Das war keine klare Antwort. Sag zum Beispiel „Du darfst das“ oder „Nein“."
            )
        decision = spoken.decision
        if decision != "deny":
            if step.plugin or step.needs_secret:
                raise RequestError("Das geht nur per Klick.")
            if time.monotonic() - step.asked_at > self._settings.voice_approval_s:
                raise RequestError("Diese Frage ist schon älter. Erlauben geht nur noch per Klick.")
            if step.is_critical and not may_be_critical:
                raise RequestError("Das ist eine kritische Aktion. Erlauben geht nur per Klick.")
            if step.is_critical and not spoken.is_explicit:
                raise RequestError("Das ist eine kritische Aktion. Sag ausdrücklich „Erlauben“.")
            if not step.grantable:
                decision = "once"  # less than what was said, never more
            elif decision == "once" and step.is_blind and not ONLY_ONCE.search(text):
                decision = "task"  # which program is in front stays unknown for every step
            elif decision == "session" and step.is_critical:
                decision = "task"
        self.decide(client, step_id, decision, approval=approval, source="voice")

    def decide(
        self,
        client: Send,
        step_id: int,
        decision: str,
        secret: str = "",
        *,
        approval: str = "",
        source: Literal["click", "voice"] = "click",
    ) -> None:
        """Answer an approval request of the session the client is attached to."""
        step, waiting = self._asked(client, step_id, approval)
        if (decision == "enable") != bool(step.plugin) and decision != "deny":
            raise RequestError("Diese Antwort passt nicht zur Anfrage.")
        if step.needs_secret and decision != "deny" and not secret:
            raise RequestError("Gib zuerst das Passwort ein.")
        if decision == "session" and not _for_session(step):
            raise RequestError("Das lässt sich nicht für die ganze Sitzung erlauben.")
        waiting.set_result(_Answer(decision, secret=secret if step.needs_secret else ""))
        # On the desktop, the list has to say which window was meant.
        names_window = step.call.name in CONTROLS and not step.is_sensitive
        title = step.title if names_window else safe_title(step.call.name, step.title)
        title = self._policy.without_secrets(title)
        self._journal.add(f"Freigabe: {title}", "CGD", DECIDED[decision], source)

    def undo(self, client: Send, step_id: int) -> None:
        session_id = self._clients.get(client) or 0
        if session_id in self._running:
            raise RequestError("Bitte warte, bis die laufende Antwort fertig ist.")
        found = self._store.step(session_id, step_id)
        if found is None or not _can_undo(found[1]):
            raise RequestError("Das lässt sich nicht rückgängig machen.")
        ref, step = found
        try:
            self._toolbox.undo(step.undo, self._grants.grant(session_id))
        except ToolError as e:
            raise RequestError(f"Nicht rückgängig gemacht: {e}") from e
        step = replace(step, undone=True)
        self._store.save_step(step)
        self._publish(session_id, p.StepChanged(task_id=ref.turn_id, step=_step_view(step)))

    def questions(self, session_id: int) -> list[str]:
        return [turn.question for turn in self._turns_of(session_id)]

    def change(self, session_id: int, change: SessionChange) -> None:
        """Rename, pin, mark, sort or archive a session, as the user wants."""
        if "title" in change:
            change["title"] = " ".join(change["title"].split())
        for kind, group_id in (
            ("section", change.get("section_id")),
            ("project", change.get("project_id")),
        ):
            if group_id is not None and self._group(group_id).kind != kind:
                raise RequestError("Dorthin lässt sich das Gespräch nicht verschieben.")
        if session_id in self._trashed or not self._store.change_session(session_id, change):
            raise RequestError("Dieses Gespräch gibt es nicht mehr.")
        self._sessions_changed()

    def groups(self) -> Sequence[Group]:
        return self._store.groups()

    def add_group(self, kind: GroupKind, name: str) -> Group:
        """A new section or project, or the one that already has this name."""
        name = _group_name(name)
        for group in self._store.groups():
            if group.kind == kind and group.name.casefold() == name.casefold():
                return group
        group = self._store.add_group(kind, name)
        self._sessions_changed()
        return group

    def rename_group(self, group_id: int, name: str) -> None:
        self._group(group_id)
        self._store.rename_group(group_id, _group_name(name))
        self._sessions_changed()

    def delete_group(self, group_id: int) -> None:
        """Only the section or project. Its conversations stay."""
        self._group(group_id)
        self._store.delete_group(group_id)
        self._sessions_changed()

    def _group(self, group_id: int) -> Group:
        if found := next((g for g in self._store.groups() if g.id == group_id), None):
            return found
        raise RequestError("Diesen Abschnitt oder dieses Projekt gibt es nicht mehr.")

    def trash(self, session_id: int) -> None:
        """Hide a session that is about to be deleted. Until then, `restore` brings it back."""
        self._leave(session_id)
        self._store.trash_session(session_id, True)
        self._trashed.add(session_id)
        self._show_nothing_of(session_id)

    def restore(self, session_id: int) -> None:
        self._store.trash_session(session_id, False)
        self._trashed.discard(session_id)
        self._sessions_changed()

    def trashed(self) -> Sequence[int]:
        return self._store.trashed()

    def _leave(self, session_id: int) -> None:
        """End everything that still happens in a session."""
        if session_id in self._running:
            raise RequestError("Bitte brich zuerst die laufende Antwort ab.")
        if job := self._summarising.pop(session_id, None):
            job.cancel()
        self._end_grants(session_id, "Gespräch gelöscht")
        self._offers.pop(session_id, None)
        self._agendas.pop(session_id, None)

    def _show_nothing_of(self, session_id: int) -> None:
        for client, attached in list(self._clients.items()):
            if attached == session_id:
                self.attach(client, None)
        self._sessions_changed()

    def delete(self, session_id: int) -> None:
        """Remove a session for good. Files that were created or changed stay as they are."""
        turns = self._turns_of(session_id)
        self._leave(session_id)
        self._store.delete_session(session_id)
        self._trashed.discard(session_id)
        kept = [trace for trace in self._traces if trace.session_id != session_id]
        self._traces = deque(kept, maxlen=KEPT_TRACES)
        self._show_nothing_of(session_id)
        for step in (s for turn in turns for s in turn.steps if s.undo):
            try:
                self._toolbox.forget(step.undo)
            except ToolError as e:
                log.warning("A backup was not removed: %s", e)

    def _turns_of(self, session_id: int) -> Sequence[Turn]:
        if not (turns := self._store.turns(session_id)):
            raise RequestError("Dieses Gespräch gibt es nicht.")
        return turns

    # Answering

    async def _answer(
        self, running: _Running, context: tuple[Message, ...], profile: Profile, question: str
    ) -> None:
        """Let the model work until it answers without requesting another tool.

        A larger task is a loop of its own around that: plan, execute, judge every round, and go
        on until no goal is open. `question` is the one it began with, also after "weiter".
        """
        # Everything that is started from here on belongs to this answer.
        telemetry.current_task.set(running.ref.turn_id)
        telemetry.note(
            "task.start",
            session=running.ref.session_id,
            profile=profile,
            messages=len(context),
            context_tokens=cost(context),
            is_agent=running.is_agent,
        )
        trace = Trace(running.ref.session_id, datetime.now(UTC), running.view.question)
        running.trace = trace
        known = context  # the plan is no evidence
        reason = needs_plan(question) or ("vom Nutzer gewünscht" if running.is_agent else "")
        if running.agenda:
            trace.add("Fortsetzung", running.agenda.status())
        elif reason:
            context = (*context, *await self._plan(running, context, reason, question))
        rounds = LARGE_ROUNDS if running.agenda else MAX_ROUNDS
        nudges, nudged_at = NUDGES, -1
        is_paused = False
        running.free_tokens = self._input_limit(profile) - cost(context)
        corrections = CORRECTIONS + bool(reason)
        is_reviewed = False
        is_reminded = False
        redo: tuple[Message, ...] = ()  # an old draft, until there is a new one
        reminder: tuple[Message, ...] = ()
        for number in range(rounds + 1):
            if (agenda := running.agenda) and self._free_tokens(running) < CONDENSE_BELOW:
                await self._condense(running, context)
            state = ()
            if agenda and running.steps:
                state = (Message("user", PAUSED if is_paused else agenda.status()),)
            messages = (*context, *step_messages(running.seen_steps), *state, *reminder)
            reminder = redo  # afterwards, the calls that a hint caused speak for themselves
            is_full = (
                number == rounds or self._free_tokens(running) - cost(state) < MIN_RESULT_TOKENS * 2
            )
            # Whoever goes on calling after that would only repeat the same refusal. With other
            # goals to go on with, it gets another chance.
            refusals = 4 if agenda else 2
            is_stuck = [s.code for s in running.steps[-refusals:]] == [RETRY_LIMIT] * refusals
            last = is_full or is_stuck or is_paused
            if is_full and number:
                running.notices.append("Zu umfangreich: Die Aufgabe ist vielleicht unvollständig.")
            tools = () if last else self._toolbox.schemas
            request = ChatRequest(self._system, messages, profile, tools)
            checker = Checker(
                question,
                known,
                running.steps,
                datetime.now().date(),
                is_large=bool(reason),
            )
            running.checker = checker
            # Known gaps have to be named, so such an answer is checked before it is heard.
            # A briefing is told in one piece, without what the model writes in between.
            running.is_held = bool(reason) or checker.is_risky() or running.briefing is not None
            calls = await self._generate(running, request)
            hint = "" if calls or last or is_reminded else _reminder(running, context)
            if hint:
                is_reminded = True
                reminder = (Message("assistant", running.answer), Message("user", hint))
                trace.add("Hinweis", hint)
                if running.is_held:
                    running.draft = ""
                else:
                    self._release(running)
                    self._text_added(running, "\n\n")
                continue
            if calls and not last:
                if running.briefing is not None:
                    running.draft = ""
                self._release(running)
            else:
                if agenda and agenda.open and not last and not admits_a_gap(running.answer):
                    # The draft itself may be what was open.
                    draft = Message("assistant", running.answer)
                    await self._assess(running, (*messages, draft), [])
                    done = sum(outcome(s) == "Erfolg" for s in running.steps)
                    if agenda.open and nudges and done > nudged_at:
                        nudges, nudged_at = nudges - 1, done
                        reminder = (draft, Message("user", agenda.nudge()))
                        trace.add("Noch offen", "\n".join(goal.what for goal in agenda.open))
                        running.draft = ""
                        continue
                found = checker.findings(running.answer)
                if agenda and not is_paused:
                    found += agenda.findings(running.answer)
                problems = [finding.text for finding in found]
                if not (last or problems or is_reviewed) and deserves_review(
                    running.steps, is_large=bool(reason)
                ):
                    is_reviewed = True
                    draft = Message("assistant", running.answer)
                    problems = await self._review(running, (*messages, draft), question)
                if problems and corrections and not last:
                    corrections -= 1
                    trace.add("Prüfung", "\n".join(problems))
                    told = correction(problems, running.view.text)
                    draft = Message("assistant", running.answer)
                    reminder = (draft, Message("user", told))
                    note = after_correction(question, running.view.text)
                    redo = (draft, Message("user", note))
                    running.draft = ""
                    continue
                self._release(running)
                self._report(running, found, is_checked=checker.has_evidence)
                break
            text = running.view.text
            before = len(running.steps)
            for call in calls[:MAX_CALLS_PER_ROUND]:
                step = Step(0, number, text, call, title=call.name)
                step = await self._run_step(running, step)
                text = ""
                if agenda and step.state is StepState.INTERRUPTED:
                    is_paused = True  # until the user says so, nothing else of it is carried out
                    break
            if agenda:
                await self._judge(running, context, running.steps[before:], is_paused=is_paused)
        if not running.view.text.strip():
            if not running.steps:
                raise ModelError("Das Modell hat keine Antwort geliefert.")
            running.notices.append("Das Modell hat dazu nichts weiter geschrieben.")
        question = running.view.question
        is_expected = asks_to_remember(question) or asks_to_forget(question)
        is_expected = is_expected and not running.is_about_grant
        # A button may be called "Merken" as well.
        if (is_expected or claims_to_remember(running.view.text)) and not any(
            s.state is StepState.OK
            and (
                s.call.name in ("remember", "forget")
                or s.call.name in SCHEDULING
                or s.origin is Origin.SCREEN
            )
            for s in running.steps
        ):
            # Models sometimes claim to have done it without calling the tool.
            running.notices.append("Am Gedächtnis wurde nichts geändert.")
        if _only_promised(running):
            running.notices.append(NOT_SCHEDULED)
        if claims_to_act(running.view.text) and not any(
            s.state is StepState.OK and s.call.name not in LOOKING for s in running.steps
        ):
            running.notices.append(
                "Bei dieser Antwort wurde nichts gespeichert, geändert oder geöffnet."
            )
        if missing := _unchecked(running):
            running.notices.append(f"Nicht geprüft: {' und '.join(missing)}.")
        if _only_opened(running):
            running.notices.append("Das Programm wurde nur geöffnet, eingegeben wurde nichts.")
        if _is_unread(running):
            running.notices.append(UNREAD)
        if not running.steps and claims_to_have_looked(running.view.text):
            running.notices.append("Bei dieser Antwort wurde nicht wirklich nachgesehen.")
        seen = "\n".join([m.content for m in context if m.role != "assistant"])
        seen += "\n".join([s.result for s in running.steps])
        if unknown := [link for link in LINK.findall(running.view.text) if link not in seen]:
            # Models invent plausible sources, so the user has to know which ones are unverified.
            running.notices.append(
                f"Nicht geprüft, vielleicht erfunden: {', '.join(dict.fromkeys(unknown))}"
            )
        if offer := running.offer:
            # Asked by the program, so that "Ja" means exactly this.
            asked = f"Soll ich in dieser Sitzung sensible Daten {offer.rights} dürfen?"
            self._text_added(running, f"\n\n{asked}")
            self._offers[running.ref.session_id] = offer

    # Planning and checking

    async def _plan(
        self, running: _Running, context: tuple[Message, ...], reason: str, question: str
    ) -> tuple[Message, ...]:
        """Think before a larger task. Without a usable plan, the task begins all the same."""
        self._thinking(running, "planning")
        tools = [schema.name for schema in self._toolbox.schemas]
        messages = (*context, Message("user", ASK_FOR_PLAN))
        text, seconds = await self._ask_model(
            messages, plan_schema(tools), PLAN_TOKENS, PLAN_SECONDS
        )
        plan = read_plan(text, tools)
        assert running.trace
        if plan is None:
            running.trace.add("Plan", f"Kein brauchbarer Plan ({reason}).")
            if running.is_agent:
                running.agenda = Agenda.whole(question)
            return ()
        lines = [f"Anlass: {reason} ({seconds:.1f} s)", *plan.lines()]
        running.trace.add("Plan", "\n".join(lines))
        running.agenda = Agenda.of(question, plan)
        return plan_messages(plan)

    async def _judge(
        self,
        running: _Running,
        context: tuple[Message, ...],
        steps: list[Step],
        *,
        is_paused: bool,
    ) -> None:
        """After every round: what was really achieved, and what comes next."""
        assert running.agenda and running.trace
        running.trace.add("Schritt", running.agenda.record(steps))
        for path, content in written_files(steps).items():
            is_there = await self._read_back(running, path, content)
            running.agenda.files[path.rpartition("/")[2]] = is_there
            running.trace.add("Datei", f"{path}: {'bestätigt' if is_there else 'nicht bestätigt'}")
        if not is_paused:
            await self._assess(running, (*context, *step_messages(running.seen_steps)), steps)

    async def _assess(
        self, running: _Running, messages: tuple[Message, ...], steps: list[Step]
    ) -> None:
        """Without steps, a draft of the answer is judged."""
        agenda = running.agenda
        assert agenda and running.trace
        agenda.has_success |= not steps
        self._thinking(running, "working", agenda.headline)
        asked = Message("user", agenda.question_for(steps, is_draft=not steps))
        text, _ = await self._ask_model(
            (*messages, asked), Assessment.model_json_schema(), ASSESS_TOKENS, ASSESS_SECONDS
        )
        if told := agenda.apply(read_assessment(text)):
            running.trace.add("Bewertung", "\n".join(told))
        self._thinking(running, "working", agenda.headline)

    async def _read_back(self, running: _Running, path: str, content: str | None) -> bool:
        """Whether a file that was written really exists and contains it. Only reads, by the same
        rules as every other call."""
        grant = self._grants.grant(running.ref.session_id)
        try:
            call = ToolCall("read_file", {"path": path})
            action = await asyncio.to_thread(self._toolbox.prepare, call, grant)
            exposure = replace(_exposure(running.steps, running.earlier), grant=grant)
            if self._policy.decide(action, exposure).outcome != "allow":
                return False
            work = asyncio.to_thread(self._toolbox.execute, action, _no_undo, _never)
            output = await asyncio.wait_for(work, READ_TIMEOUT_S)
        except (ToolError, StorageError, TimeoutError) as e:
            telemetry.note("read_back.failed", level=logging.WARNING, error=e)
            return False
        return bool(output.images) or is_same(content, output.text)

    async def _condense(self, running: _Running, context: tuple[Message, ...]) -> None:
        """Make room in the middle of a larger task. What is still needed is noted before."""
        assert running.agenda and running.trace
        newest = running.steps[-1].round if running.steps else 0
        old = {s.id for s in running.steps if s.round < newest} - running.condensed
        if not old:
            return
        text, _ = await self._ask_model(
            (*context, *step_messages(running.seen_steps), Message("user", ASK_FOR_NOTES)),
            Notes.model_json_schema(),
            NOTE_TOKENS,
            NOTE_SECONDS,
        )
        running.agenda.notes = [*running.agenda.notes, *read_notes(text)][-15:]
        running.condensed |= old
        running.trace.add("Platz", f"{len(old)} ältere Ergebnisse gekürzt.")

    def _free_tokens(self, running: _Running) -> int:
        return running.free_tokens - cost(step_messages(running.seen_steps))

    async def _review(
        self, running: _Running, messages: tuple[Message, ...], question: str
    ) -> list[str]:
        """Let the model compare its draft with the results. Only for larger tasks."""
        self._thinking(running, "checking")
        question = question[:500]
        text, seconds = await self._ask_model(
            (*messages, Message("user", ASK_FOR_REVIEW.format(question=question))),
            review_schema(),
            REVIEW_TOKENS,
            REVIEW_SECONDS,
        )
        problems = read_review(text, running.answer)
        assert running.trace
        if problems is None:
            running.trace.add("Gegenlesen", f"Nicht möglich ({seconds:.1f} s).")
        elif not problems:
            running.trace.add("Gegenlesen", f"Nichts gefunden ({seconds:.1f} s).")
        return problems or []

    async def _ask_model(
        self, messages: tuple[Message, ...], schema: dict[str, Any], tokens: int, seconds: float
    ) -> tuple[str, float]:
        """An internal question. With the same beginning as the task, it costs little time."""
        request = ChatRequest(
            self._system, messages, Profile.TOOLS, self._toolbox.schemas, schema, tokens
        )
        start = time.monotonic()
        text = ""
        try:
            async with (
                asyncio.timeout(seconds),
                aclosing(self._model.stream(request)) as events,
            ):
                async for event in events:
                    if isinstance(event, TextDelta):
                        text += event.text
        except (ModelError, TimeoutError) as e:
            telemetry.note("internal_question.failed", level=logging.WARNING, error=e)
            text = ""
        return text, time.monotonic() - start

    def _report(self, running: _Running, found: list[Finding], *, is_checked: bool) -> None:
        """What could not be cleared up belongs to the answer, so that it is read aloud as well."""
        assert running.trace
        if found:
            notices = "\n".join(finding.notice for finding in found)
            self._text_added(running, f"\n\n{notices}")
            running.trace.add("Offen", notices)
        elif is_checked:
            running.trace.add("Ergebnis", "Zahlen, Daten und Quellen passen zu den Schritten.")

    def _write(self, running: _Running, text: str) -> None:
        """Show what the model writes, but sentences with numbers only once they are checked."""
        running.draft += text
        if running.is_held or not (end := releasable(running.draft)):
            return
        passage = running.draft[:end]
        line = running.view.text.rpartition("\n")[2]  # "Montag, " may already be shown
        if (
            running.checker
            and any(c.isdigit() for c in passage)
            and not running.checker.is_fine(line + passage)
        ):
            running.is_held = True
            return
        running.draft = running.draft[end:]
        self._text_added(running, passage)

    def _release(self, running: _Running) -> None:
        if draft := running.draft:
            running.draft = ""
            self._text_added(running, draft)

    async def _generate(self, running: _Running, request: ChatRequest) -> list[ToolCall]:
        calls: list[ToolCall] = []
        async with aclosing(self._model.stream(request)) as events:
            async for event in events:
                match event:
                    case ThinkingDelta() if running.view.thinking not in ("running", "limit"):
                        self._thinking(running, "running")
                    case ThinkingStopped():
                        self._thinking(running, "limit")
                        running.notices.append("Denklimit erreicht: Bitte prüfe das Ergebnis.")
                    case TextDelta(text=text):
                        self._write(running, text)
                    case ToolCallRequested(call=call):
                        calls.append(call)
                    case Finished():
                        running.stats = p.Stats(
                            first_text_s=running.first_text_s or 0,
                            tokens_per_second=event.tokens_per_second,
                            context_tokens=event.prompt_tokens + event.output_tokens,
                        )
                        if event.reason == "length":
                            running.notices.append("Antwort wegen Längenlimit abgeschnitten.")
                    case _:
                        pass
        return calls

    async def _run_step(self, running: _Running, step: Step) -> Step:
        """Validate, authorise and execute one call. Every outcome becomes a result."""
        start, waited = time.monotonic(), running.waited_s
        # The model can also ask for something that does not exist, with any text as its name.
        is_known = any(schema.name == step.call.name for schema in self._toolbox.schemas)
        tool = step.call.name if is_known else "unknown"
        state = "cancelled"
        try:
            step = await self._try_step(running, step, is_first=True)
            if step.code == FOCUS_UNKNOWN and step.state is StepState.RUNNING:
                # The program is open, but does not tell. Knowing that, it is judged once more.
                step = await self._try_step(running, replace(step, code=""), is_first=False)
            state = step.state.value
        finally:
            waited = running.waited_s - waited
            telemetry.note(
                "tool",
                tool=tool,
                state=state,
                code=step.code or None,
                seconds=time.monotonic() - start - waited,
                waited_s=waited or None,
                result_chars=len(step.result),
            )
        if step.state is StepState.INTERRUPTED:
            # The situation has changed, so an old "no" does not answer the next question.
            running.refused.clear()
        return step

    async def _try_step(self, running: _Running, step: Step, *, is_first: bool) -> Step:
        call = step.call
        while True:
            grant = self._grants.grant(running.ref.session_id)
            step = replace(step, is_sensitive=_knows_secrets(running))
            try:
                action = await asyncio.to_thread(self._toolbox.prepare, call, grant)
                action = replace(action, turn_id=running.ref.turn_id, resumes=running.resumes)
                action = replace(action, request=_request(running))
            except ToolError as e:
                step = replace(step, code=e.code)
                if reason := _repeats(running, call):
                    step = replace(step, code=RETRY_LIMIT)
                    return self._put_step(running, step, StepState.ERROR, reason)
                if code := _misses_too_often(running.steps, call):
                    step = replace(step, code=code)
                    return self._put_step(running, step, StepState.ERROR, MISSED[code])
                if e.code in CORRECTABLE and (reason := _gives_up(running.steps, call)):
                    step = replace(step, code=RETRY_LIMIT)
                    return self._put_step(running, step, StepState.ERROR, reason)
                return self._put_step(running, step, StepState.ERROR, str(e))
            step = replace(step, title=action.title, detail=action.detail)
            if not action.control and (reason := _repeats(running, call)):
                step = replace(step, code=RETRY_LIMIT)
                return self._put_step(running, step, StepState.ERROR, reason)
            if code := _misses_too_often(running.steps, call):
                step = replace(step, code=code)
                return self._put_step(running, step, StepState.ERROR, MISSED[code])
            if action.control and (reason := _gives_up(running.steps, call)):
                step = replace(step, code=RETRY_LIMIT)
                return self._put_step(running, step, StepState.ERROR, reason)

            # Computed for every call, as the previous one may have brought in something new.
            exposure = _exposure(running.steps, running.earlier)
            exposure = replace(exposure, grant=grant, sent=running.sent)
            exposure = replace(exposure, is_unsure=_is_unsure(running.steps))
            decision = self._policy.decide(action, exposure)
            if decision.outcome != "allow":
                telemetry.note(
                    "policy",
                    tool=call.name,
                    outcome=decision.outcome,
                    risk=action.risk.name.lower(),
                    plugin=decision.plugin or None,
                )
            if decision.is_sensitive:
                step = replace(step, is_sensitive=True)
                action = replace(action, is_sensitive=True)
            if decision.hides:
                hidden = ToolCall(call.name, dict.fromkeys(call.arguments, HIDDEN))
                step = replace(step, call=hidden, detail="")
            elif action.shown:
                step = replace(step, call=action.shown)
            if decision.outcome == "deny":
                if decision.needs_grant:
                    changes = bool(action.writes) or action.control is not None
                    can_change = changes or (running.offer is not None and running.offer.can_change)
                    running.offer = Grant(can_change=can_change)
                return self._put_step(running, step, StepState.DENIED, decision.reason)
            key_word = decision.grant or call.name
            scopes = running.granted | self._scopes.get(running.ref.session_id, set())
            if decision.outcome == "allow" or (decision.grantable and key_word in scopes):
                running.sent += decision.sends
                break
            key = _refusal_key(action, decision, exposure)
            if key in running.refused:
                reason = "Das hat der Nutzer schon abgelehnt."
                if key == GOING_ON:
                    reason = "Der Nutzer wollte nach der Unterbrechung nicht weitermachen."
                return self._put_step(running, step, StepState.DENIED, reason)
            kind = f"{call.name} {decision.grant}"
            if running.refusals[kind] >= MAX_REFUSALS and not decision.plugin:
                return self._put_step(running, step, StepState.DENIED, REFUSED_OFTEN)
            plugin = self._plugins.state(decision.plugin).name if decision.plugin else ""
            needs_secret = action.control is not None and action.control.kind == "secret"
            step = replace(
                step,
                warning=self._hint(running, decision),
                grantable=decision.grantable,
                plugin=plugin,
                needs_secret=needs_secret and not plugin,
                is_critical=decision.is_critical,
                is_blind=decision.is_blind,
                approval=token_hex(8),
                asked_at=time.monotonic(),
            )
            step = self._put_step(running, step, StepState.WAITING)
            asked = time.monotonic()
            answer = await self._ask(running, step)
            running.waited_s += time.monotonic() - asked
            telemetry.note(
                "approval",
                tool=call.name,
                decision="expired" if answer.is_expired else answer.decision,
                seconds=time.monotonic() - asked,
            )
            if answer.decision == "deny":
                if not answer.is_expired:
                    running.refused.add(key)
                    running.refusals[kind] += 1
                return self._put_step(running, step, StepState.DENIED, answer.reason)
            if decision.plugin:
                try:
                    self._plugins.turn(decision.plugin, True)
                except StorageError as e:
                    return self._put_step(running, step, StepState.ERROR, str(e))
                continue  # with the plugin turned on, there is more to see and to decide
            if self._grants.grant(running.ref.session_id) != action.grant:
                continue  # what the user has seen may no longer be permitted
            if answer.decision in ("task", "session") and decision.grantable:
                running.granted.add(key_word)
            if answer.decision == "session" and _for_session(step):
                self._scopes.setdefault(running.ref.session_id, set()).add(key_word)
            running.sent += decision.sends
            action = replace(action, approved=True, secret=answer.secret)
            break
        if action.is_sensitive and not action.control:
            self._grants.record(call.name, action.title)
        step = self._put_step(running, step, StepState.RUNNING)
        asks_next = is_first and call.name in ("type_text", "press_keys")
        return await self._execute(running, step, action, asks_next=asks_next)

    def _hint(self, running: _Running, decision: Decision) -> str:
        """The long explanation about windows appears only once in a task."""
        if not decision.is_blind:
            return decision.reason
        kind = decision.grant or "control"
        if kind in running.explained:
            return STILL_UNKNOWN
        running.explained.add(kind)
        return decision.reason

    async def _ask(self, running: _Running, step: Step) -> _Answer:
        waiting: asyncio.Future[_Answer] = asyncio.get_running_loop().create_future()
        running.approvals[step.id] = waiting
        try:
            async with asyncio.timeout(self._settings.approval_timeout_s):
                return await waiting
        except TimeoutError:
            return _Answer("deny", "Die Anfrage ist ohne Antwort abgelaufen.", is_expired=True)
        except asyncio.CancelledError:
            self._put_step(running, step, StepState.DENIED, "Vom Nutzer abgebrochen.")
            raise
        finally:
            del running.approvals[step.id]

    async def _execute(
        self, running: _Running, step: Step, action: Action, *, asks_next: bool = False
    ) -> Step:
        """With `asks_next`, an unknown window is no failure yet: the user is asked next."""
        undo = ""
        stop = threading.Event()

        def save_undo(data: str) -> None:
            nonlocal undo
            undo = data
            self._store.save_step(replace(self._for_saving(step), undo=data))

        def is_stopped() -> bool:
            """A command in a project also ends together with the permission for it."""
            grant = self._grants.grant(running.ref.session_id)
            is_closed = action.folder is not None and (
                grant is None or grant.project != action.folder
            )
            return stop.is_set() or is_closed

        def work() -> tuple[StepState, ToolOutput]:
            try:
                output = self._toolbox.execute(action, save_undo, is_stopped)
                return StepState.ERROR if output.is_failed else StepState.OK, output
            except Interrupted as e:
                return StepState.INTERRUPTED, _failure(e)
            except ToolError as e:
                return StepState.ERROR, _failure(e)
            except StorageError as e:
                return StepState.ERROR, ToolOutput(str(e))
            except Exception as e:
                # The message of an unknown error may contain what was read.
                details = None if action.grant else e
                kind = type(e).__name__
                log.error("Tool %s failed: %s", action.call.name, kind, exc_info=details)
                message = "Interner Fehler, Details stehen im Protokoll."
                return StepState.ERROR, ToolOutput(message)

        job = asyncio.ensure_future(asyncio.to_thread(work))
        changes = action.writes or action.command or action.remembers or action.forgets
        shows_page = action.url and action.app  # goes on at the desktop, so it has to stop there
        if not (changes or action.control or shows_page):
            return await self._wait_for_reading(running, step, action, job)
        cancelled = False
        while not job.done():
            try:
                await asyncio.wait([job])
            except asyncio.CancelledError:
                # A change that has begun is completed and recorded before the task ends.
                cancelled = True
                stop.set()
        state, output = self._still_permitted(running, action, *job.result())
        if asks_next and output.code == FOCUS_UNKNOWN and not cancelled:
            return replace(step, code=output.code)
        result, images = fitting(output, self._result_budget(running))
        # A failed change has either not begun or can still be reversed by hand.
        step = replace(step, state=state, result=result, undo=undo if state is StepState.OK else "")
        step = replace(step, origin=output.origin, links=output.links, images=images)
        step = replace(step, code=output.code)
        step = replace(step, is_sensitive=step.is_sensitive or output.is_sensitive)
        self._note_use(running, step, action, output)
        step = self._change_step(running, step)
        if cancelled:
            raise asyncio.CancelledError
        return step

    def _note_use(self, running: _Running, step: Step, action: Action, output: ToolOutput) -> None:
        """Commands are listed as well, because they could read everything in the project."""
        opened = self._grants.get(running.ref.session_id)
        if opened is None or not (action.is_masked or action.folder or output.concealed):
            return
        title = f"{action.title}: {action.command}" if action.command else action.title
        title = self._policy.without_secrets(" ".join(title.split()))[:300]
        self._grants.record_use(title, output.concealed, "durch Projekt-Freigabe erlaubt")
        if action.is_masked and step.undo:
            opened.undos.append(step)

    def _still_permitted(
        self, running: _Running, action: Action, state: StepState, output: ToolOutput
    ) -> tuple[StepState, ToolOutput]:
        """What was read is dropped if the user has withdrawn the permission meanwhile."""
        if output.is_sensitive and self._grants.grant(running.ref.session_id) != action.grant:
            return StepState.ERROR, ToolOutput("Die Sitzungs-Freigabe ist inzwischen beendet.")
        if output.is_withheld and running.offer is None and names_sensitive(running.view.question):
            # The model only learns that something is hidden, so it might deny that it exists.
            running.offer = Grant(can_change=bool(CHANGES.search(running.view.question)))
        return state, output

    async def _wait_for_reading(
        self,
        running: _Running,
        step: Step,
        action: Action,
        job: asyncio.Future[tuple[StepState, ToolOutput]],
    ) -> Step:
        """Nothing is changed, so the thread can be left alone when nobody needs its result."""
        try:
            done, _ = await asyncio.wait([job], timeout=READ_TIMEOUT_S)
        except asyncio.CancelledError:
            self._change_step(running, replace(step, state=StepState.ERROR, result="Abgebrochen."))
            raise
        if done:
            state, output = self._still_permitted(running, action, *job.result())
        else:
            state, output = StepState.ERROR, ToolOutput("Das hat zu lange gedauert.")
        self._note_use(running, step, action, output)
        result, images = fitting(output, self._result_budget(running))
        step = replace(step, state=state, result=result, images=images)
        step = replace(step, is_sensitive=step.is_sensitive or output.is_sensitive)
        return self._change_step(running, replace(step, origin=output.origin, links=output.links))

    def _result_budget(self, running: _Running) -> int:
        free = self._free_tokens(running) - MIN_RESULT_TOKENS * 3
        if running.agenda:  # other sources need room as well
            free = min(free, int(running.free_tokens * RESULT_SHARE))
        return max(MIN_RESULT_TOKENS, free)

    def _put_step(self, running: _Running, step: Step, state: StepState, result: str = "") -> Step:
        """Show a step for the first time, or again."""
        if step.id:
            return self._change_step(running, replace(step, state=state, result=result))
        return self._new_step(running, step, state, result)

    def _new_step(self, running: _Running, step: Step, state: StepState, result: str = "") -> Step:
        step = replace(step, state=state, result=result)
        step = replace(step, id=self._store.add_step(running.ref, self._for_saving(step)).id)
        running.steps.append(step)
        self._show_step(running, step, text="")
        return step

    def _change_step(self, running: _Running, step: Step) -> Step:
        self._store.save_step(self._for_saving(replace(step, result=brief(step))))
        running.steps = [step if s.id == step.id else s for s in running.steps]
        self._show_step(running, step, text=running.view.text)
        return step

    def _show_step(self, running: _Running, step: Step, text: str) -> None:
        running.view = running.view.model_copy(
            update={"steps": list(map(_step_view, running.steps)), "text": text}
        )
        event = p.StepChanged(task_id=running.ref.turn_id, step=_step_view(step))
        self._publish(running.ref.session_id, event)

    def _text_added(self, running: _Running, text: str) -> None:
        if running.first_text_s is None:
            running.first_text_s = time.monotonic() - running.start
        running.view = running.view.model_copy(update={"text": running.view.text + text})
        event = p.TextAdded(task_id=running.ref.turn_id, text=text)
        self._publish(running.ref.session_id, event)

    def _thinking(self, running: _Running, state: str, detail: str = "") -> None:
        running.view = running.view.model_copy(update={"thinking": state, "detail": detail})
        event = p.Thinking.model_validate(
            {"task_id": running.ref.turn_id, "thinking": state, "detail": detail}
        )
        self._publish(running.ref.session_id, event)

    def _finish(self, running: _Running, task: asyncio.Task[None]) -> None:
        state, failure = TaskState.COMPLETED, ""
        if task.cancelled():
            state = TaskState.CANCELLED
        elif error := task.exception():
            state, failure = TaskState.FAILED, type(error).__name__
            if isinstance(error, (ModelError, StorageError)):
                running.notices.append(str(error))
            else:
                details = None if _knows_secrets(running) else error
                log.error("Answer failed: %s", type(error).__name__, exc_info=details)
                running.notices.append("Interner Fehler, Details stehen im Protokoll.")
        if state is TaskState.FAILED and running.is_held and running.draft.strip():
            running.notices.append("Dieser Text wurde nicht mehr geprüft.")
        if state is not TaskState.CANCELLED or not running.is_held:
            self._release(running)
        text = running.view.text
        telemetry.note(
            "task.end",
            task=running.ref.turn_id,
            level=logging.WARNING if failure else logging.INFO,
            state=state,
            failure=failure or None,
            seconds=time.monotonic() - running.start,
            first_text_s=running.first_text_s,
            waited_s=running.waited_s or None,
            steps=len(running.steps),
            notices=len(running.notices),
            answer_chars=len(text),
        )
        knows = _knows_secrets(running)
        if running.trace and running.trace.entries and not knows:
            self._traces.append(running.trace)
        if running.agenda and running.agenda.open and not knows:
            self._agendas[running.ref.session_id] = running.agenda
        try:
            saved = ANSWER_NOT_SAVED if knows and text.strip() else text
            self._store.finish_turn(running.ref, saved, state)
        except StorageError as e:
            log.error("Answer could not be saved: %s", e)
            running.notices.append(f"Die Antwort wurde nicht gespeichert. {e}")
        session_id = running.ref.session_id
        del self._running[session_id]
        if knows and (opened := self._grants.get(session_id)):
            # For the next questions, as long as the grant lasts.
            steps = tuple(replace(s, result=brief(s), images=()) for s in running.steps)
            ref, question = running.ref, running.view.question
            opened.turns[ref.turn_id] = Turn(
                ref.turn_id, question, text, state, datetime.now(UTC), steps
            )
        self._publish(
            session_id,
            p.TaskFinished(
                task_id=running.ref.turn_id,
                state=state,
                notice=" ".join(running.notices) or None,
                stats=running.stats,
            ),
        )
        running.finished.set()
        if running.is_outdated:
            self._refresh(session_id)
        if not self._closing:
            job = asyncio.create_task(self._summarise(session_id))
            self._summarising[session_id] = job
            job.add_done_callback(lambda job: self._summarised(session_id, job))

    # Summarising

    async def _summarise(self, session_id: int) -> None:
        """Shorten a long session while the user is idle. A new question cancels this."""
        limit = self._input_limit(Profile.BACKGROUND)
        old_summary = self._store.summary(session_id)
        turns = self._store.turns(session_id)
        old = turns_to_summarise(
            turns,
            old_summary,
            above=min(self._settings.summarise_above_tokens, limit // 2),
            keep=min(self._settings.keep_recent_tokens, limit // 3),
            limit=limit - (estimate_tokens(old_summary.text) if old_summary else 0),
        )
        if not old:
            return
        await asyncio.sleep(self._settings.summarise_after_idle_s)
        text = ""
        message = Message("user", transcript(old, old_summary))
        request = ChatRequest(self._summary_prompt, (message,), Profile.BACKGROUND)
        async with aclosing(self._model.stream(request)) as events:
            async for event in events:
                if isinstance(event, TextDelta):
                    text += event.text
        if not text.strip():
            raise ModelError("Leere Zusammenfassung.")
        summary = Summary(old[-1].id, text.strip())
        self._store.save_summary(session_id, summary)

        # Let Ollama read the shortened conversation now, not when the user asks again.
        context = build_context(turns, summary, "", datetime.now(UTC), limit, self._memory.facts())
        warm_up = ChatRequest(
            self._system,
            context.messages,
            Profile.BACKGROUND,
            self._toolbox.schemas,
            max_output_tokens=1,
        )
        async with aclosing(self._model.stream(warm_up)) as events:
            async for _ in events:
                pass

    def _summarised(self, session_id: int, job: asyncio.Task[None]) -> None:
        if self._summarising.get(session_id) is job:
            del self._summarising[session_id]
        if not job.cancelled() and (error := job.exception()):
            log.warning("Session %s was not summarised: %s", session_id, error)

    def _input_limit(self, profile: Profile) -> int:
        reserved = self._settings.profile(profile).max_output_tokens + 500
        schemas = sum(
            estimate_tokens(s.description + repr(s.parameters)) for s in self._toolbox.schemas
        )
        return self._settings.context_tokens - reserved - estimate_tokens(self._system) - schemas

    def _publish(self, session_id: int, event: p.ServerEvent) -> None:
        for client, attached in list(self._clients.items()):
            if attached == session_id:
                client(event)

    def _sessions_changed(self) -> None:
        self.announce(p.SessionsChanged())


def _group_name(name: str) -> str:
    if name := " ".join(name.split()):
        return name
    raise RequestError("Ein Name fehlt.")


def _knows_secrets(running: _Running) -> bool:
    """Whether the model has seen something that must not be saved."""
    return running.earlier.sensitive or any(s.is_sensitive for s in running.steps)


def _grant_view(opened: OpenGrant | None) -> p.GrantView | None:
    if opened is None:
        return None
    project = str(opened.grant.project or "")
    return p.GrantView(label=opened.grant.label, until=opened.until, project=project)


def _exposure(steps: Sequence[Step], before: Exposure) -> Exposure:
    return Exposure(
        private=before.private or any(s.origin is Origin.PRIVATE for s in steps),
        web=before.web or any(s.origin is Origin.WEB for s in steps),
        screen=before.screen or any(s.origin is Origin.SCREEN for s in steps),
        was_interrupted=_was_interrupted(steps),
        sensitive=before.sensitive or any(s.is_sensitive for s in steps),
        links=(*before.links, *(link for s in steps for link in s.links)),
        questions=before.questions,
        is_unattended=before.is_unattended,
    )


def _is_unsure(steps: Sequence[Step]) -> bool:
    """Whether the last input may have failed, so that another chat could still be open."""
    for step in reversed(steps):
        if step.call.name in ("look_at_screen", "read_all") and step.state is StepState.OK:
            return False
        # A refusal has touched nothing, so what was before it still counts.
        is_input = step.call.name in ("click", "press_keys", "type_text", "open_app")
        if is_input and step.state is not StepState.DENIED:
            return step.state is not StepState.OK or bool(step.code)
    return False


def _was_interrupted(steps: Sequence[Step]) -> bool:
    """Whether the user has taken over mouse and keyboard, and not agreed to going on since."""
    for step in reversed(steps):
        if step.state is StepState.INTERRUPTED:
            return True
        # A list of the windows touches nothing, so it says nothing about going on.
        is_control = step.origin is Origin.SCREEN and step.call.name != LIST_WINDOWS
        # Something that had no effect was carried out as well.
        was_done = step.state is StepState.OK or step.code == NO_STATE_CHANGE
        if was_done and is_control:
            return False
    return False


def _failure(e: ToolError) -> ToolOutput:
    return ToolOutput(f"{e} [{e.code}]" if e.code else str(e), code=e.code)


def _gives_up(steps: Sequence[Step], call: ToolCall) -> str:
    """Why a step on the desktop is not tried again in this answer, or an empty text."""
    same = [s for s in steps if s.call == call and s.id and s.code not in CORRECTABLE]
    failed = sum(s.state in (StepState.ERROR, StepState.INTERRUPTED) for s in same)
    interrupted = sum(s.code == "OVERRIDE_DETECTED" for s in steps)
    if sum(s.state is StepState.ERROR and s.call.name in CONTROLS for s in steps) >= MAX_FAILED:
        return (
            f"Nicht mehr versucht: In dieser Antwort sind schon {MAX_FAILED} Schritte am "
            "Bildschirm gescheitert. Der Nutzer hat nichts abgelehnt. Sag ihm, was geklappt hat, "
            "welcher Schritt nicht und warum. [RETRY_LIMIT]"
        )
    if failed < MAX_TRIES and interrupted < MAX_TRIES:
        return ""
    return (
        f"Nicht noch einmal versucht: Das ist in dieser Antwort schon {MAX_TRIES}-mal gescheitert. "
        "Der Nutzer hat nichts abgelehnt. Sag ihm in einem Satz, woran es lag, und versuche es "
        "erst wieder, wenn er darum bittet. [RETRY_LIMIT]"
    )


MISSED = {
    MISS_LIMIT: (
        f"Nicht geklickt: Die letzten {MISSES_IN_A_ROW} Klicks haben ihr Ziel verfehlt. Prüfe erst "
        "mit look_at_screen, ob ein falscher Dialog offen ist, und schließe ihn mit press_keys "
        "escape. Ist keiner offen, nimm die Tastatur oder read_all. Sonst hör auf und sag dem "
        "Nutzer genau, was jetzt zu sehen ist und was fehlt. [MISS_LIMIT]"
    ),
    RETRY_LIMIT: (
        "Nicht mehr geklickt: Auch danach haben Klicks ihr Ziel verfehlt. Der Nutzer hat nichts "
        "abgelehnt. Sag ihm genau, was jetzt eingestellt ist und was fehlt. [RETRY_LIMIT]"
    ),
}


def _misses_too_often(steps: Sequence[Step], call: ToolCall) -> str:
    """The code with which another click is refused, or an empty text."""
    if call.name not in ("click", "drag"):
        return ""
    missed = recovered = refused = 0
    for step in steps:
        if step.call.name in ("click", "drag"):
            if step.code in (MISS_LIMIT, RETRY_LIMIT):
                refused += 1
            elif step.code in MISSES:
                missed += 1
            elif step.state is StepState.OK:
                missed = 0
        elif step.call.name in RECOVERS and step.state is StepState.OK:
            recovered += missed >= MISSES_IN_A_ROW
            missed = 0
    if missed < MISSES_IN_A_ROW:
        return ""
    return RETRY_LIMIT if recovered or refused else MISS_LIMIT


def _repeats(running: _Running, call: ToolCall) -> str:
    """Why the very same call is not carried out once more, or an empty text."""
    same = [s for s in running.steps if s.call == call and s.id]
    failed = [s for s in same if s.state is StepState.ERROR and s.code not in CORRECTABLE]
    if len(failed) >= MAX_SAME and call.name not in CONTROLS:
        way = OTHER_WAYS.get(call.name, "einen anderen Weg")
        return (
            f"Nicht noch einmal versucht: Genau das ist schon {MAX_SAME}-mal gescheitert. Der "
            f"Nutzer hat nichts abgelehnt. Nimm {way}, oder nenne es als Lücke. [RETRY_LIMIT]"
        )
    if call.name not in UNCHANGING:
        return ""
    changed = max((s.id for s in running.steps if s.call.name not in LOOKING), default=0)
    known = [
        s
        for s in same
        if s.state is StepState.OK and s.id > changed and s.id not in running.condensed
    ]
    if len(known) < MAX_SAME:
        return ""
    return (
        f"Nicht noch einmal ausgeführt: Das Ergebnis steht schon {MAX_SAME}-mal oben und hat sich "
        "nicht geändert. Arbeite damit weiter. [RETRY_LIMIT]"
    )


def _no_undo(data: str) -> None:
    """Reading changes nothing."""


def _never() -> bool:
    return False


def _refusal_key(action: Action, decision: Decision, exposure: Exposure) -> str:
    """What the user need not refuse again in this answer."""
    if decision.plugin:
        return f"plugin {decision.plugin}"
    if exposure.was_interrupted and action.control:
        return GOING_ON
    return json.dumps([action.call.name, dict(action.call.arguments)], sort_keys=True)


def _reminder(running: _Running, context: Sequence[Message]) -> str:
    """What the model is told once if it stops before the work is done."""
    if missing := _unchecked(running):
        if any(s.state is StepState.INTERRUPTED for s in running.steps):
            return ""  # the user is busy, and decides whether to go on
        return BRIEFING_OPEN.format(areas="; ".join(f"{a} ({AREAS[a][0]})" for a in missing))
    has_tried = any(s.call.name in REACHING for s in running.steps)
    if not has_tried and blames_system(running.view.question, running.answer):
        return ONLY_BLAMED
    has_failed = any(s.code in STUCK and s.call.name in CONTROLS for s in running.steps)
    if has_failed and guesses_cause(running.view.question, running.answer):
        return ONLY_GUESSED
    if _only_asked(running):
        return ONLY_ASKED
    if _only_opened(running):
        return ONLY_OPENED
    if _only_described(running):
        return ONLY_DESCRIBED
    return REMINDER if _only_promised(running) or _only_claimed(running, context) else ""


def _only_promised(running: _Running) -> bool:
    """Whether the answer promises a reminder that does not exist."""
    return (
        asks_to_schedule(running.view.question)
        and claims_to_schedule(running.answer)
        and not _has_scheduled(running)
    )


def _has_scheduled(running: _Running) -> bool:
    return any(s.call.name in SCHEDULING and s.state is StepState.OK for s in running.steps)


def _unchecked(running: _Running) -> list[str]:
    """Which parts of a briefing were neither read nor tried without success."""
    if running.briefing is None:
        return []
    done = [s for s in running.steps if s.state is StepState.OK]
    read = [
        s.result
        for s in done
        if s.call.name == READ_ALL and not AREAS["WhatsApp"][1].search(s.title)
    ]
    later = in_next_week(running.briefing)
    was_read = {
        "Kalender": bool(read),
        # Turning the page is not reading it. If its days were misread, a second view counts.
        "Kalender der nächsten Woche": (
            not (later and read) or len(read) > 1 or names_one_of(read[0], later)
        ),
        "WhatsApp": any(s.call.name == CHECK_MESSAGES for s in done),
    }

    def has_failed(area: str) -> bool:
        """The reason is known, for example a login or a plugin that is off."""
        return any(
            (s.state is not StepState.OK or "die Anmeldung" in s.result)
            and s.code != "USE_CHECK_MESSAGES"
            and AREAS[area][1].search(f"{s.title} {dict(s.call.arguments)} {s.result}")
            for s in running.steps
            if s.call.name in TRIED
        )

    return [area for area in AREAS if not (was_read[area] or has_failed(area))]


def _only_asked(running: _Running) -> bool:
    """Whether the model has begun to look at a program, but asks before it looks further."""
    used = [s for s in running.steps if s.call.name in CONTROLS]
    if not any(s.state is StepState.OK for s in used):
        return False
    if any(
        s.state in (StepState.INTERRUPTED, StepState.DENIED)
        or s.code in (RETRY_LIMIT, SCROLL_LIMIT)
        for s in running.steps
    ):
        return False  # then the user really has to decide, or there is no more to see
    has_read = any(s.call.name == READ_ALL and s.state is StepState.OK for s in used)
    text = running.answer
    return asks_to_look(text) or (is_unfinished(text) and not has_read)


def _only_opened(running: _Running) -> bool:
    """Whether the task stops after opening a program, although something was to be entered."""
    done = [step.call.name for step in running.steps]
    return (
        any(name in OPENING for name in done)
        and all(name in OPENING | LOOKING for name in done)
        and all(step.state is StepState.OK for step in running.steps)
        and asks_for_input(running.view.question)
        and not running.answer.rstrip().endswith("?")  # something is missing, so it asks
    )


def _only_described(running: _Running) -> bool:
    """Whether the model, having begun to operate a program, tells the user what to click."""
    used = [s for s in running.steps if s.call.name in CONTROLS or s.call.name in OPENING]
    is_free = all(s.state in (StepState.OK, StepState.ERROR) for s in used)
    is_stuck = any(s.code == RETRY_LIMIT for s in used)
    return bool(used) and is_free and not is_stuck and only_describes(running.answer)


def _request(running: _Running) -> str:
    """What the user wants. "Ja, weiter" is about what was asked before."""
    questions = running.earlier.questions[-2:-1] if running.resumes else ()
    return "\n".join([*questions, running.view.question])


def _is_unread(running: _Running) -> bool:
    """Whether the answer tells contents, although what contains them was not opened."""
    acted = [s for s in running.steps if s.call.name in ACTING]
    if not acted or acted[-1].state not in (StepState.ERROR, StepState.INTERRUPTED):
        return False
    # "Ja, weiter" is about what was asked before.
    questions = running.earlier.questions[-2 if running.resumes else -1 :]
    return any(map(tells_contents, questions))


def _was_stopped(steps: Sequence[Step]) -> bool:
    """Whether an answer ended because of the user or because something had no effect."""
    return any(
        step.state is StepState.INTERRUPTED or any(code in step.result for code in STOPPED_AT)
        for step in steps
    )


def _only_claimed(running: _Running, context: Sequence[Message]) -> bool:
    if only_announces(running.answer, bool(running.steps)):
        # "Ich werde dich um acht erinnern" is done, once it is scheduled.
        return not (_has_scheduled(running) and claims_to_schedule(running.answer))
    if running.steps:
        return False
    # "Where did you save it?" is answered truthfully without another call.
    is_first = not any(m.role == "tool" for m in context)
    text = running.answer
    return claims_to_have_looked(text) or (is_first and claims_to_act(text))


def _can_undo(step: Step) -> bool:
    return bool(step.undo) and not step.undone and step.state in (StepState.OK, StepState.UNKNOWN)


def _for_session(step: Step) -> bool:
    return step.grantable and not (step.is_critical or step.is_sensitive)


def _voice(step: Step) -> Literal["yes", "critical", "never"]:
    if step.plugin or step.needs_secret:
        return "never"
    return "critical" if step.is_critical else "yes"


def _step_view(step: Step) -> p.StepView:
    return p.StepView(
        id=step.id,
        text_before=step.text_before,
        title=step.title,
        detail=step.detail,
        state=step.state,
        result=brief(step),
        can_undo=_can_undo(step),
        undone=step.undone,
        warning=step.warning if step.state is StepState.WAITING else "",
        grantable=step.grantable and step.state is StepState.WAITING,
        for_session=_for_session(step) and step.state is StepState.WAITING,
        plugin=step.plugin if step.state is StepState.WAITING else "",
        needs_secret=step.needs_secret and step.state is StepState.WAITING,
        approval=step.approval if step.state is StepState.WAITING else "",
        voice=_voice(step) if step.state is StepState.WAITING else "never",
        is_blind=step.is_blind and step.state is StepState.WAITING,
    )


def fitting(output: ToolOutput, tokens: int) -> tuple[str, tuple[bytes, ...]]:
    images = output.images[: tokens // IMAGE_TOKENS]
    text = _shorten(output.text, tokens - len(images) * IMAGE_TOKENS)
    if missing := len(output.images) - len(images):
        text += f"\n[Nicht gezeigt, weil der Platz nicht reicht: die letzten {missing} Bilder]"
    return text, images


def _shorten(text: str, tokens: int) -> str:
    if estimate_tokens(text) <= tokens:
        return text
    note = "\n[… gekürzt, weil der Platz für diese Aufgabe nicht reicht]"
    return text.encode()[: tokens * 3 - 100].decode(errors="ignore") + note
