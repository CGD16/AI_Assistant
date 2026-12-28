import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field

from cgd import protocol as p
from cgd.config import Settings
from cgd.domain.errors import ModelError, RequestError, StorageError
from cgd.domain.models import (
    ChatRequest,
    Finished,
    Message,
    Profile,
    SessionInfo,
    Summary,
    TaskState,
    TextDelta,
    ThinkingDelta,
    ThinkingStopped,
    Turn,
    TurnRef,
)
from cgd.domain.ports import ChatModel, ConversationStore
from cgd.orchestrator.context import (
    build_context,
    estimate_tokens,
    transcript,
    turns_to_summarise,
)

log = logging.getLogger(__name__)

Send = Callable[[p.ServerEvent], None]
"""Delivers an event to one client. Must neither block nor raise."""


@dataclass(eq=False, slots=True)
class _Running:
    ref: TurnRef
    view: p.ActiveTask
    notices: list[str]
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
    ):
        self._model = model
        self._store = store
        self._settings = settings
        self._system = system_prompt
        self._summary_prompt = summary_prompt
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
                    p.TurnView(question=t.question, answer=t.answer, state=t.state)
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
        session_id = self._clients.get(client)
        if session_id in self._running:
            raise RequestError("In diesem Gespräch läuft bereits eine Antwort.")
        turns: Sequence[Turn] = ()
        summary = None
        if session_id is not None:
            turns, summary = self._store.turns(session_id), self._store.summary(session_id)
        context = build_context(turns, summary, text, self._input_limit(profile))
        request = ChatRequest(self._system, context.messages, profile)

        if session_id is not None and (job := self._summarising.pop(session_id, None)):
            job.cancel()
        ref = self._store.begin_turn(session_id, text, profile)
        running = _Running(ref, p.ActiveTask(task_id=ref.turn_id, question=text), [])
        if context.omitted_turns:
            running.notices.append("Ältere Teile des Gesprächs passten nicht mehr in den Kontext.")
        self._running[ref.session_id] = running
        running.task = asyncio.create_task(self._answer(running, request))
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

    async def _answer(self, running: _Running, request: ChatRequest) -> None:
        start = time.monotonic()
        first: float | None = None
        session, task_id = running.ref.session_id, running.ref.turn_id
        async with aclosing(self._model.stream(request)) as events:
            async for event in events:
                match event:
                    case ThinkingDelta() if running.view.thinking == "no":
                        self._thinking(running, "running")
                    case ThinkingStopped():
                        self._thinking(running, "limit")
                        running.notices.append("Denklimit erreicht: Bitte prüfe das Ergebnis.")
                    case TextDelta(text=text):
                        first = first or time.monotonic() - start
                        running.view = running.view.model_copy(
                            update={"text": running.view.text + text}
                        )
                        self._publish(session, p.TextAdded(task_id=task_id, text=text))
                    case Finished():
                        running.stats = p.Stats(
                            first_text_s=first or 0,
                            tokens_per_second=event.tokens_per_second,
                            context_tokens=event.prompt_tokens + event.output_tokens,
                        )
                        if event.reason == "length":
                            running.notices.append("Antwort wegen Längenlimit abgeschnitten.")
                    case _:
                        pass
        if first is None:
            raise ModelError("Das Modell hat keine Antwort geliefert.")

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
            if isinstance(error, ModelError):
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

    async def _summarise(self, session_id: int) -> None:
        """Shorten a long session while the user is idle. A new question cancels this."""
        limit = self._input_limit(Profile.BACKGROUND)
        old_summary = self._store.summary(session_id)
        turns = self._store.turns(session_id)
        old = turns_to_summarise(
            turns,
            old_summary,
            above=min(self._settings.summarise_above_tokens, limit * 2 // 3),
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
        context = build_context(turns, summary, "", limit)
        warm_up = ChatRequest(
            self._system, context.messages, Profile.BACKGROUND, max_output_tokens=1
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
        return self._settings.context_tokens - reserved - estimate_tokens(self._system)

    def _publish(self, session_id: int, event: p.ServerEvent) -> None:
        for client, attached in list(self._clients.items()):
            if attached == session_id:
                client(event)

    def _sessions_changed(self) -> None:
        for client in list(self._clients):
            client(p.SessionsChanged())
