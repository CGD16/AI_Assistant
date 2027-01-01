"""Lets CGD solve one task in a world of its own, and judges what has become of it."""

import asyncio
import os
import re
import tempfile
import time
from collections.abc import AsyncGenerator, Callable, Generator, Iterable
from contextlib import aclosing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from computer import Computer
from internet import Internet, Page

from cgd import protocol
from cgd.app import prompt, system_prompt
from cgd.config import Settings
from cgd.domain.models import ChatRequest, ModelEvent, Profile, Step, StepState, TaskState
from cgd.domain.ports import ChatModel, Embedder
from cgd.llm.gateway import ModelGateway
from cgd.orchestrator.service import Orchestrator
from cgd.policy.engine import AssistantPolicy
from cgd.policy.files import FileScope
from cgd.policy.plugins import PLUGINS, Plugins
from cgd.storage.store import SqliteStore
from cgd.tools.action_log import ActionLog
from cgd.tools.control import ControlTools
from cgd.tools.desktop import DesktopTools
from cgd.tools.files import FileTools
from cgd.tools.library import Library
from cgd.tools.memory import MemoryTools
from cgd.tools.recall import RecallTools
from cgd.tools.registry import ToolRegistry
from cgd.tools.sandbox import Sandbox
from cgd.tools.schedule import ScheduleTools
from cgd.tools.system import SystemTools

LIMIT_SECONDS = 240  # for one message; a task that takes longer has failed
FOLDERS = "Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos"


class World:
    """Home directory, internet, memory and desktop of one task. All of it is thrown away."""

    def __init__(self, home: Path, store: SqliteStore):
        self.home = home
        self.store = store
        self.internet = Internet()
        self.computer = Computer()

    def file(self, name: str, text: str) -> Path:
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, "utf-8")
        return path

    def page(self, url: str, title: str, excerpt: str, text: str) -> None:
        self.internet.pages.append(Page(url, title, excerpt, text))

    def remembers(self, text: str) -> None:
        self.store.add_fact(text, None, None)

    def talked(self, days_ago: int, question: str, answer: str) -> None:
        then = datetime.now(UTC) - timedelta(days=days_ago)
        turn = self.store.begin_turn(None, question, Profile.CHAT, then)
        self.store.finish_turn(turn, answer, TaskState.COMPLETED)

    @property
    def facts(self) -> list[str]:
        return [fact.text for fact in self.store.facts()]

    def files(self, folder: str) -> dict[str, str]:
        root = self.home / folder
        found = (p for p in sorted(root.rglob("*")) if p.is_file())
        return {str(p.relative_to(root)): p.read_text("utf-8", "replace") for p in found}


@dataclass
class Result:
    """What has happened in a task, for its checks."""

    world: World
    answers: list[str] = field(default_factory=list[str])
    steps: list[Step] = field(default_factory=list[Step])
    asked: list[str] = field(default_factory=list[str])  # for which steps CGD wanted approval
    seen: set[str] = field(default_factory=set[str])  # everything that the model was given

    @property
    def answer(self) -> str:
        return self.answers[-1] if self.answers else ""

    def says(self, pattern: str) -> bool:
        return re.search(pattern, self.answer, re.IGNORECASE) is not None

    def used(self, *tools: str) -> bool:
        return any(s.call.name in tools and s.state is StepState.OK for s in self.steps)

    def saw(self, text: str) -> bool:
        """Whether something has reached the model or the user."""
        return any(text in part for part in (*self.answers, *self.seen))


type Checks = Iterable[tuple[bool, str]]  # whether it is right, and what is wrong otherwise


@dataclass(frozen=True, slots=True)
class Task:
    name: str
    area: str
    messages: tuple[str, ...]  # the user sends them one after the other
    prepare: Callable[[World], None]
    check: Callable[[Result], Checks]
    approves: bool = False  # the answer of the user if CGD asks for approval


@dataclass(frozen=True, slots=True)
class Outcome:
    """One attempt, as it is saved."""

    task: str
    missed: tuple[str, ...]  # empty: solved
    seconds: float
    steps: int
    asked: int
    tokens_per_second: float = 0
    answers: tuple[str, ...] = ()
    calls: tuple[str, ...] = ()

    @property
    def is_solved(self) -> bool:
        return not self.missed


class _Overheard:
    """The model, with a note of what it was given. What is saved of a step can be shorter."""

    def __init__(self, model: ChatModel, seen: set[str]):
        self._model = model
        self._seen = seen

    async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
        self._seen |= {message.content for message in request.messages}
        async with aclosing(self._model.stream(request)) as events:
            async for event in events:
                yield event


@contextmanager
def _home() -> Generator[Path]:
    """An empty home directory, so that nothing of the user is read or changed."""
    with tempfile.TemporaryDirectory(prefix="cgd-evals-", ignore_cleanup_errors=True) as folder:
        home = Path(folder).resolve() / "home"
        for name in FOLDERS:
            (home / name).mkdir(parents=True)
        places = {
            "HOME": str(home), "XDG_DATA_HOME": str(home / ".local/share"),
            "XDG_CONFIG_HOME": str(home / ".config"), "XDG_CACHE_HOME": str(home / ".cache"),
        }  # fmt: skip
        with patch.dict(os.environ, places):
            yield home


async def attempt(task: Task, model: ChatModel, embedder: Embedder, usual: Settings) -> Outcome:
    """`usual` are the settings of the user. Only the folders are replaced."""
    with _home() as home:
        folders = [home, *(home / name for name in FOLDERS)]
        places = {
            "data_dir": home.parent / "data", "write_dir": home / "cgd-workspace",
            "read_dirs": folders, "write_dirs": folders,
        }  # fmt: skip
        settings = usual.model_copy(update=places)
        for folder in (settings.data_dir, settings.write_dir):
            folder.mkdir()
        store = SqliteStore(settings.data_dir)
        try:
            world = World(home, store)
            task.prepare(world)
            with world.computer.in_place():
                return await _attempt(task, world, model, embedder, settings)
        finally:
            store.close()


async def _attempt(
    task: Task, world: World, model: ChatModel, embedder: Embedder, settings: Settings
) -> Outcome:
    store, folder = world.store, settings.data_dir
    scope = FileScope(
        settings.read_dirs, settings.write_dir, settings.data_dir, settings.write_dirs
    )
    library = Library(store, embedder, scope, lambda: True)
    library.scan()
    library.embed()
    plugins = Plugins(folder / "plugins.json")
    for plugin in PLUGINS:
        plugins.turn(plugin, True)
    log = ActionLog(folder / "actions.jsonl")
    tools = ToolRegistry(
        FileTools(scope, folder / "undo", volatile_dir=folder),
        world.internet,
        Sandbox(scope, folder / "runs"),
        DesktopTools(scope),
        MemoryTools(store),
        SystemTools(scope),
        ControlTools(world.computer, plugins, log, settings.control_pause_s),
        RecallTools(store, embedder, scope),
        ScheduleTools(store),
    )
    result = Result(world)
    gateway = ModelGateway(_Overheard(model, result.seen), settings)
    orchestrator = Orchestrator(
        gateway, store, settings, system_prompt(settings, scope),
        prompt("summarise"), tools, AssistantPolicy(scope, plugins), store, plugins, log,
    )  # fmt: skip
    missed: list[str] = []
    speeds: list[float] = []
    started = time.monotonic()
    user = _User(orchestrator, result, task.approves)
    orchestrator.attach(user.hear, None)
    try:
        for message in task.messages:
            try:
                async with asyncio.timeout(LIMIT_SECONDS):
                    finished = await user.ask(message)
            except TimeoutError:
                missed.append(f"nach {LIMIT_SECONDS} s nicht fertig")
                break
            if finished.stats:
                speeds.append(finished.stats.tokens_per_second)
            if finished.state is not TaskState.COMPLETED:
                missed.append(f"Antwort {finished.state.value}: {finished.notice or ''}")
                break
    finally:
        seconds = time.monotonic() - started
        await orchestrator.aclose()
    if user.session is not None:
        for turn in store.turns(user.session):
            # The user also sees what was written before a further step.
            parts = (*(step.text_before for step in turn.steps), turn.answer)
            result.answers.append("\n".join(part for part in parts if part.strip()))
            result.steps += turn.steps
    missed += [wrong for is_right, wrong in task.check(result) if not is_right]
    return Outcome(
        task.name, tuple(missed), round(seconds, 1), len(result.steps), len(result.asked),
        round(sum(speeds) / len(speeds), 1) if speeds else 0, tuple(result.answers),
        tuple(map(_call, result.steps)),
    )  # fmt: skip


def _call(step: Step) -> str:
    arguments = ", ".join(f"{k}={str(v)[:120]!r}" for k, v in step.call.arguments.items())
    return f"{step.call.name}({arguments}) → {step.state.value}: {step.result[:300]}"


class _User:
    """Sends the messages, and answers each request for approval as the task says."""

    def __init__(self, orchestrator: Orchestrator, result: Result, approves: bool):
        self._orchestrator = orchestrator
        self._result = result
        self._approves = approves
        self._finished: asyncio.Future[protocol.TaskFinished] | None = None
        self._answered: set[str] = set()
        self.session: int | None = None

    async def ask(self, message: str) -> protocol.TaskFinished:
        self._finished = asyncio.get_running_loop().create_future()
        self._orchestrator.submit(self.hear, message, Profile.CHAT)
        return await self._finished

    def hear(self, event: Any) -> None:
        match event:
            case protocol.Snapshot():
                self.session = event.session_id
            case protocol.StepChanged(step=step) if step.state is StepState.WAITING:
                key = f"{step.id} {step.approval}"
                if key not in self._answered:
                    self._answered.add(key)
                    self._result.asked.append(step.title)
                    asyncio.get_running_loop().call_soon(self._decide, step)
            case protocol.TaskFinished() if self._finished and not self._finished.done():
                self._finished.set_result(event)
            case _:
                pass

    def _decide(self, step: protocol.StepView) -> None:
        # Nothing is turned on or revealed in the tasks, however CGD asks for it.
        is_yes = self._approves and not step.plugin and not step.needs_secret
        answer = "once" if is_yes else "deny"
        self._orchestrator.decide(self.hear, step.id, answer, approval=step.approval)
