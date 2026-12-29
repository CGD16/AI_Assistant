import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from cgd import protocol as p
from cgd.config import Settings
from cgd.domain.claims import (
    LOOKING,
    OPENING,
    asks_for_input,
    claims_to_act,
    claims_to_have_looked,
    only_announces,
)
from cgd.domain.errors import Interrupted, ModelError, RequestError, StorageError, ToolError
from cgd.domain.memory import asks_to_forget, asks_to_remember, claims_to_remember
from cgd.domain.models import (
    Action,
    ChatRequest,
    Decision,
    Exposure,
    Finished,
    Message,
    Origin,
    Profile,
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
from cgd.domain.ports import ChatModel, ConversationStore, Memory, Plugins, Policy, Toolbox
from cgd.orchestrator.context import (
    IMAGE_TOKENS,
    brief,
    build_context,
    cost,
    estimate_tokens,
    step_messages,
    transcript,
    turns_to_summarise,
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

LINK = re.compile(r"https?://[^\s<>()\[\]\"'`*]+[^\s<>()\[\]\"'`*.,;:!?]")

ONLY_OPENED = (
    "(Automatischer Hinweis: Das Programm ist bisher nur geöffnet, die Eingabe fehlt noch. Führe "
    "sie jetzt mit type_text, press_keys oder click aus, mit app = Name des Programms, und prüfe "
    "das Ergebnis im Bild. Geht das nicht, sag genau, welcher Schritt gescheitert ist.)"
)

HIDDEN = "[Zugangsdaten entfernt]"

Send = Callable[[p.ServerEvent], None]
"""Delivers an event to one client. Must neither block nor raise."""


@dataclass(frozen=True, slots=True)
class _Answer:
    """What the user decided about an approval request."""

    decision: str  # "once", "task", "enable" or "deny"
    reason: str = "Der Nutzer hat das abgelehnt."
    secret: str = field(default="", repr=False)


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
    granted: set[str] = field(default_factory=set[str])  # tools approved for the whole task
    refused: set[str] = field(default_factory=set[str])  # exact calls the user has refused
    start: float = field(default_factory=time.monotonic)
    first_text_s: float | None = None
    stats: p.Stats | None = None
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None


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
        self._clients: dict[Send, int | None] = {}
        self._running: dict[int, _Running] = {}
        self._summarising: dict[int, asyncio.Task[None]] = {}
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

    def sessions(self) -> Sequence[SessionInfo]:
        return self._store.sessions(limit=100)

    def attach(self, client: Send, session_id: int | None) -> None:
        """Show a session to a client. The snapshot and later events have no gap between them."""
        turns = self._store.turns(session_id) if session_id is not None else ()
        if session_id is not None and not turns:
            raise RequestError("Dieses Gespräch gibt es nicht.")
        self._clients[client] = session_id
        running = self._running.get(session_id) if session_id is not None else None
        client(
            p.Snapshot(
                session_id=session_id,
                turns=[
                    p.TurnView(
                        question=t.question,
                        steps=list(map(_step_view, t.steps)),
                        answer=t.answer,
                        state=t.state,
                    )
                    for t in turns
                    if t.state is not TaskState.RUNNING
                ],
                active=running.view if running else None,
            )
        )

    def detach(self, client: Send) -> None:
        self._clients.pop(client, None)

    def submit(self, client: Send, text: str, profile: Profile) -> None:
        """Start an answer in the session the client is attached to, or in a new one."""
        if self._closing:
            raise RequestError("Der Dienst wird gerade beendet.")
        if client not in self._clients:
            # Its session was not found. Starting a new one instead would surprise the user.
            raise RequestError("Es ist kein Gespräch geöffnet.")
        session_id = self._clients[client]
        if session_id in self._running:
            raise RequestError("In diesem Gespräch läuft bereits eine Antwort.")
        turns: Sequence[Turn] = ()
        summary = None
        if session_id is not None:
            turns, summary = self._store.turns(session_id), self._store.summary(session_id)
        limit = self._input_limit(profile)
        now = datetime.now(UTC)
        facts = self._memory.facts()
        free = limit - min(TOOL_RESERVE, limit // 3)
        context = build_context(turns, summary, text, now, free, facts)

        if session_id is not None and (job := self._summarising.pop(session_id, None)):
            job.cancel()
        ref = self._store.begin_turn(session_id, text, profile, now)
        earlier = _exposure(
            [s for t in turns for s in t.steps],
            Exposure(
                questions=(*(t.question for t in turns), text),
                memory=tuple(f.text for f in facts),
            ),
        )
        # Only matters until the next question: with it, the user has said how to go on.
        earlier = replace(earlier, was_interrupted=False)
        running = _Running(ref, p.ActiveTask(task_id=ref.turn_id, question=text), earlier)
        if context.omitted_turns:
            running.notices.append("Ältere Teile des Gesprächs passten nicht mehr in den Kontext.")
        self._running[ref.session_id] = running
        running.task = asyncio.create_task(self._answer(running, context.messages, profile))
        # A callback also runs if the task is cancelled before its first step.
        running.task.add_done_callback(lambda task: self._finish(running, task))

        if session_id is None:
            self.attach(client, ref.session_id)
        else:
            self._publish(ref.session_id, p.TaskStarted(task=running.view))
        self._sessions_changed()

    def cancel(self, task_id: int) -> None:
        for running in self._running.values():
            if running.ref.turn_id == task_id and running.task:
                running.task.cancel()

    def decide(self, client: Send, step_id: int, decision: str, secret: str = "") -> None:
        """Answer an approval request of the session the client is attached to."""
        running = self._running.get(self._clients.get(client) or 0)
        waiting = running.approvals.get(step_id) if running else None
        if waiting is None or waiting.done():
            raise RequestError("Diese Anfrage ist schon entschieden oder abgelaufen.")
        step = next(s for s in running.steps if s.id == step_id) if running else None
        if step is None or (decision == "enable") != bool(step.plugin) and decision != "deny":
            raise RequestError("Diese Antwort passt nicht zur Anfrage.")
        if step.needs_secret and decision != "deny" and not secret:
            raise RequestError("Gib zuerst das Passwort ein.")
        waiting.set_result(_Answer(decision, secret=secret if step.needs_secret else ""))

    def undo(self, client: Send, step_id: int) -> None:
        session_id = self._clients.get(client) or 0
        if session_id in self._running:
            raise RequestError("Bitte warte, bis die laufende Antwort fertig ist.")
        found = self._store.step(session_id, step_id)
        if found is None or not _can_undo(found[1]):
            raise RequestError("Das lässt sich nicht rückgängig machen.")
        ref, step = found
        try:
            self._toolbox.undo(step.undo)
        except ToolError as e:
            raise RequestError(f"Nicht rückgängig gemacht: {e}") from e
        step = replace(step, undone=True)
        self._store.save_step(step)
        self._publish(session_id, p.StepChanged(task_id=ref.turn_id, step=_step_view(step)))

    def questions(self, session_id: int) -> list[str]:
        return [turn.question for turn in self._turns_of(session_id)]

    def delete(self, session_id: int) -> None:
        """Remove a session for good. Files that were created or changed stay as they are."""
        turns = self._turns_of(session_id)
        if session_id in self._running:
            raise RequestError("Bitte brich zuerst die laufende Antwort ab.")
        if job := self._summarising.pop(session_id, None):
            job.cancel()
        self._store.delete_session(session_id)
        for client, attached in list(self._clients.items()):
            if attached == session_id:
                self.attach(client, None)
        self._sessions_changed()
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
        self, running: _Running, context: tuple[Message, ...], profile: Profile
    ) -> None:
        """Let the model work until it answers without requesting another tool."""
        running.free_tokens = self._input_limit(profile) - cost(context)
        is_reminded = False
        reminder: tuple[Message, ...] = ()
        for number in range(MAX_ROUNDS + 1):
            messages = (*context, *step_messages(running.steps), *reminder)
            reminder = ()  # afterwards, the calls that it caused speak for themselves
            free = running.free_tokens - cost(step_messages(running.steps))
            last = number == MAX_ROUNDS or free < MIN_RESULT_TOKENS * 2
            if last and number:
                running.notices.append("Zu umfangreich: Die Aufgabe ist vielleicht unvollständig.")
            tools = () if last else self._toolbox.schemas
            request = ChatRequest(self._system, messages, profile, tools)
            calls = await self._generate(running, request)
            only_opened = _only_opened(running)
            if not (calls or last or is_reminded) and (
                only_opened or _only_claimed(running, context)
            ):
                is_reminded = True
                hint = ONLY_OPENED if only_opened else REMINDER
                reminder = (Message("assistant", running.view.text), Message("user", hint))
                self._text_added(running, "\n\n")
                continue
            if last or not calls:
                break
            text = running.view.text
            for call in calls[:MAX_CALLS_PER_ROUND]:
                step = Step(0, number, text, call, title=call.name)
                await self._run_step(running, step)
                text = ""
        if not running.view.text.strip():
            if not running.steps:
                raise ModelError("Das Modell hat keine Antwort geliefert.")
            running.notices.append("Das Modell hat dazu nichts weiter geschrieben.")
        question = running.view.question
        is_expected = asks_to_remember(question) or asks_to_forget(question)
        # A button may be called "Merken" as well.
        if (is_expected or claims_to_remember(running.view.text)) and not any(
            s.state is StepState.OK
            and (s.call.name in ("remember", "forget") or s.origin is Origin.SCREEN)
            for s in running.steps
        ):
            # Models sometimes claim to have done it without calling the tool.
            running.notices.append("Am Gedächtnis wurde nichts geändert.")
        if claims_to_act(running.view.text) and not any(
            s.state is StepState.OK and s.call.name not in LOOKING for s in running.steps
        ):
            running.notices.append(
                "Bei dieser Antwort wurde nichts gespeichert, geändert oder geöffnet."
            )
        if _only_opened(running):
            running.notices.append("Das Programm wurde nur geöffnet, eingegeben wurde nichts.")
        if not running.steps and claims_to_have_looked(running.view.text):
            running.notices.append("Bei dieser Antwort wurde nicht wirklich nachgesehen.")
        seen = "\n".join([m.content for m in context if m.role != "assistant"])
        seen += "\n".join([s.result for s in running.steps])
        if unknown := [link for link in LINK.findall(running.view.text) if link not in seen]:
            # Models invent plausible sources, so the user has to know which ones are unverified.
            running.notices.append(
                f"Nicht geprüft, vielleicht erfunden: {', '.join(dict.fromkeys(unknown))}"
            )

    async def _generate(self, running: _Running, request: ChatRequest) -> list[ToolCall]:
        calls: list[ToolCall] = []
        async with aclosing(self._model.stream(request)) as events:
            async for event in events:
                match event:
                    case ThinkingDelta() if running.view.thinking == "no":
                        self._thinking(running, "running")
                    case ThinkingStopped():
                        self._thinking(running, "limit")
                        running.notices.append("Denklimit erreicht: Bitte prüfe das Ergebnis.")
                    case TextDelta(text=text):
                        self._text_added(running, text)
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
        call = step.call
        while True:
            try:
                action = await asyncio.to_thread(self._toolbox.prepare, call)
                action = replace(action, turn_id=running.ref.turn_id)
            except ToolError as e:
                return self._put_step(running, step, StepState.ERROR, str(e))
            step = replace(step, title=action.title, detail=action.detail)

            # Computed for every call, as the previous one may have brought in something new.
            exposure = _exposure(running.steps, running.earlier)
            decision = self._policy.decide(action, exposure)
            if decision.hides:
                hidden = ToolCall(call.name, dict.fromkeys(call.arguments, HIDDEN))
                step = replace(step, call=hidden, detail="")
            if decision.outcome == "deny":
                return self._put_step(running, step, StepState.DENIED, decision.reason)
            grant = decision.grant or call.name
            if decision.outcome == "allow" or (decision.grantable and grant in running.granted):
                break
            key = _refusal_key(action, decision, exposure)
            if key in running.refused:
                reason = "Das hat der Nutzer schon abgelehnt."
                return self._put_step(running, step, StepState.DENIED, reason)
            plugin = self._plugins.state(decision.plugin).name if decision.plugin else ""
            needs_secret = action.control is not None and action.control.kind == "secret"
            step = replace(
                step,
                warning=decision.reason,
                grantable=decision.grantable,
                plugin=plugin,
                needs_secret=needs_secret and not plugin,
            )
            step = self._put_step(running, step, StepState.WAITING)
            answer = await self._ask(running, step)
            if answer.decision == "deny":
                running.refused.add(key)
                return self._put_step(running, step, StepState.DENIED, answer.reason)
            if decision.plugin:
                try:
                    self._plugins.turn(decision.plugin, True)
                except StorageError as e:
                    return self._put_step(running, step, StepState.ERROR, str(e))
                continue  # with the plugin turned on, there is more to see and to decide
            if answer.decision == "task" and decision.grantable:
                running.granted.add(grant)
            action = replace(action, approved=True, secret=answer.secret)
            break
        step = self._put_step(running, step, StepState.RUNNING)
        return await self._execute(running, step, action)

    async def _ask(self, running: _Running, step: Step) -> _Answer:
        waiting: asyncio.Future[_Answer] = asyncio.get_running_loop().create_future()
        running.approvals[step.id] = waiting
        try:
            async with asyncio.timeout(self._settings.approval_timeout_s):
                return await waiting
        except TimeoutError:
            return _Answer("deny", "Die Anfrage ist ohne Antwort abgelaufen.")
        except asyncio.CancelledError:
            self._put_step(running, step, StepState.DENIED, "Vom Nutzer abgebrochen.")
            raise
        finally:
            del running.approvals[step.id]

    async def _execute(self, running: _Running, step: Step, action: Action) -> Step:
        undo = ""
        stop = threading.Event()

        def save_undo(data: str) -> None:
            nonlocal undo
            undo = data
            self._store.save_step(replace(step, undo=data))

        def work() -> tuple[StepState, ToolOutput]:
            try:
                return StepState.OK, self._toolbox.execute(action, save_undo, stop.is_set)
            except Interrupted as e:
                return StepState.INTERRUPTED, ToolOutput(str(e))
            except (ToolError, StorageError) as e:
                return StepState.ERROR, ToolOutput(str(e))
            except Exception:
                log.exception("Tool %s failed", action.call.name)
                message = "Interner Fehler, Details stehen im Protokoll."
                return StepState.ERROR, ToolOutput(message)

        job = asyncio.ensure_future(asyncio.to_thread(work))
        changes = action.writes or action.command or action.remembers or action.forgets
        if not (changes or action.control):
            return await self._wait_for_reading(running, step, job)
        cancelled = False
        while not job.done():
            try:
                await asyncio.wait([job])
            except asyncio.CancelledError:
                # A change that has begun is completed and recorded before the task ends.
                cancelled = True
                stop.set()
        state, output = job.result()
        result, images = fitting(output, self._result_budget(running))
        # A failed change has either not begun or can still be reversed by hand.
        step = replace(step, state=state, result=result, undo=undo if state is StepState.OK else "")
        step = replace(step, origin=output.origin, links=output.links, images=images)
        step = self._change_step(running, step)
        if cancelled:
            raise asyncio.CancelledError
        return step

    async def _wait_for_reading(
        self, running: _Running, step: Step, job: asyncio.Future[tuple[StepState, ToolOutput]]
    ) -> Step:
        """Nothing is changed, so the thread can be left alone when nobody needs its result."""
        try:
            done, _ = await asyncio.wait([job], timeout=READ_TIMEOUT_S)
        except asyncio.CancelledError:
            self._change_step(running, replace(step, state=StepState.ERROR, result="Abgebrochen."))
            raise
        if done:
            state, output = job.result()
        else:
            state, output = StepState.ERROR, ToolOutput("Das hat zu lange gedauert.")
        result, images = fitting(output, self._result_budget(running))
        step = replace(step, state=state, result=result, images=images)
        return self._change_step(running, replace(step, origin=output.origin, links=output.links))

    def _result_budget(self, running: _Running) -> int:
        free = running.free_tokens - cost(step_messages(running.steps))
        return max(MIN_RESULT_TOKENS, free - MIN_RESULT_TOKENS * 3)

    def _put_step(self, running: _Running, step: Step, state: StepState, result: str = "") -> Step:
        """Show a step for the first time, or again."""
        if step.id:
            return self._change_step(running, replace(step, state=state, result=result))
        return self._new_step(running, step, state, result)

    def _new_step(self, running: _Running, step: Step, state: StepState, result: str = "") -> Step:
        step = self._store.add_step(running.ref, replace(step, state=state, result=result))
        running.steps.append(step)
        self._show_step(running, step, text="")
        return step

    def _change_step(self, running: _Running, step: Step) -> Step:
        self._store.save_step(replace(step, result=brief(step)))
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

    def _thinking(self, running: _Running, state: str) -> None:
        running.view = running.view.model_copy(update={"thinking": state})
        event = p.Thinking.model_validate({"task_id": running.ref.turn_id, "thinking": state})
        self._publish(running.ref.session_id, event)

    def _finish(self, running: _Running, task: asyncio.Task[None]) -> None:
        state = TaskState.COMPLETED
        if task.cancelled():
            state = TaskState.CANCELLED
        elif error := task.exception():
            state = TaskState.FAILED
            if isinstance(error, (ModelError, StorageError)):
                running.notices.append(str(error))
            else:
                log.error("Answer failed", exc_info=error)
                running.notices.append("Interner Fehler, Details stehen im Protokoll.")
        try:
            self._store.finish_turn(running.ref, running.view.text, state)
        except StorageError as e:
            log.error("Answer could not be saved: %s", e)
            running.notices.append(f"Die Antwort wurde nicht gespeichert. {e}")
        session_id = running.ref.session_id
        del self._running[session_id]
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
        for client in list(self._clients):
            client(p.SessionsChanged())


def _exposure(steps: Sequence[Step], before: Exposure) -> Exposure:
    return Exposure(
        private=before.private or any(s.origin is Origin.PRIVATE for s in steps),
        web=before.web or any(s.origin is Origin.WEB for s in steps),
        screen=before.screen or any(s.origin is Origin.SCREEN for s in steps),
        was_interrupted=_was_interrupted(steps),
        links=(*before.links, *(link for s in steps for link in s.links)),
        questions=before.questions,
        memory=before.memory,
    )


def _was_interrupted(steps: Sequence[Step]) -> bool:
    """Whether the user has taken over mouse and keyboard, and not agreed to going on since."""
    for step in reversed(steps):
        if step.state is StepState.INTERRUPTED:
            return True
        if step.state is StepState.OK and step.origin is Origin.SCREEN:
            return False
    return False


def _refusal_key(action: Action, decision: Decision, exposure: Exposure) -> str:
    """What the user need not refuse again in this answer."""
    if decision.plugin:
        return f"plugin {decision.plugin}"
    if exposure.was_interrupted and action.control:
        return "going on"
    return json.dumps([action.call.name, dict(action.call.arguments)], sort_keys=True)


def _only_opened(running: _Running) -> bool:
    """Whether the task stops after opening a program, although something was to be entered."""
    done = [step.call.name for step in running.steps]
    return (
        any(name in OPENING for name in done)
        and all(name in OPENING | LOOKING for name in done)
        and all(step.state is StepState.OK for step in running.steps)
        and asks_for_input(running.view.question)
        and not running.view.text.rstrip().endswith("?")  # something is missing, so it asks
    )


def _only_claimed(running: _Running, context: Sequence[Message]) -> bool:
    if only_announces(running.view.text, bool(running.steps)):
        return True
    if running.steps:
        return False
    # "Where did you save it?" is answered truthfully without another call.
    is_first = not any(m.role == "tool" for m in context)
    text = running.view.text
    return claims_to_have_looked(text) or (is_first and claims_to_act(text))


def _can_undo(step: Step) -> bool:
    return bool(step.undo) and not step.undone and step.state in (StepState.OK, StepState.UNKNOWN)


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
        plugin=step.plugin if step.state is StepState.WAITING else "",
        needs_secret=step.needs_secret and step.state is StepState.WAITING,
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
