"""Keeps what the user has opened for a session, and what may only be known as long as it lasts.

Everything here is only in memory. The database never gets the contents, not even meanwhile.
"""

import asyncio
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from cgd.domain.grants import Grant
from cgd.domain.models import Origin, Step, StepState, ToolCall, Turn
from cgd.domain.ports import Journal
from cgd.orchestrator.context import brief

NAME = "Sitzungs-Freigabe für sensible Daten"
NOT_SAVED = "[Sensible Daten, nicht gespeichert]"
ANSWER_NOT_SAVED = "[Antwort mit sensiblen Daten, nicht gespeichert]"
# Arguments that say where something happened, not what it contained.
HARMLESS = frozenset({"path", "paths", "source", "target", "app", "name", "then_press", "keys"})
# Their results only name files, or that something has worked.
SAYS_LITTLE = frozenset(
    {
        "write_file", "edit_file", "create_folder", "copy_file", "move_path", "delete_paths",
        "list_directory", "open_app", "open_file",
    }
)  # fmt: skip
# Their titles only name keys and programs, and quote what is clicked.
CONTROLS = frozenset(
    {
        "look_at_screen", "click", "scroll", "read_all", "press_keys", "type_text",
        "enter_password", "switch_to_app", "close_app", "list_windows", "focus_window",
        "arrange_windows",
    }
)  # fmt: skip
# Then the result is only a remark of the program.
KEPT = (StepState.WAITING, StepState.RUNNING, StepState.DENIED)


@dataclass(eq=False, slots=True)
class OpenGrant:
    grant: Grant
    until: datetime | None
    turns: dict[int, Turn] = field(default_factory=dict[int, Turn])  # with their real contents
    timer: asyncio.TimerHandle | None = None


class SessionGrants:
    def __init__(self, journal: Journal, minutes: float, ended: Callable[[int, OpenGrant], None]):
        self._journal = journal
        self._minutes = minutes
        self._ended = ended
        self._open: dict[int, OpenGrant] = {}

    def __iter__(self) -> Iterator[int]:
        return iter(list(self._open))

    def get(self, session_id: int | None) -> OpenGrant | None:
        return self._open.get(session_id) if session_id is not None else None

    def grant(self, session_id: int) -> Grant | None:
        return found.grant if (found := self._open.get(session_id)) else None

    def start(self, session_id: int, grant: Grant) -> OpenGrant:
        """A new statement of the user replaces the one before."""
        before = self._open.get(session_id)
        if before and before.timer:
            before.timer.cancel()
        until = None
        opened = OpenGrant(grant, until, before.turns if before else {})
        if self._minutes:
            opened.until = datetime.now().astimezone() + timedelta(minutes=self._minutes)
            opened.timer = asyncio.get_running_loop().call_later(
                self._minutes * 60, self.end, session_id, "Zeit abgelaufen"
            )
        self._open[session_id] = opened
        self._journal.add(f"{NAME}: {grant.label}", "CGD", "vom Nutzer erteilt")
        return opened

    def end(self, session_id: int, reason: str) -> None:
        if (opened := self._open.pop(session_id, None)) is None:
            return
        if opened.timer:
            opened.timer.cancel()
        self._journal.add(NAME, "CGD", f"beendet: {reason}")
        self._ended(session_id, opened)
        opened.turns.clear()

    def record(self, tool: str, title: str) -> None:
        self._journal.add(safe_title(tool, title), "CGD", "durch Sitzungs-Freigabe erlaubt")


def for_database(step: Step, without_secrets: Callable[[str], str]) -> Step:
    """What happened, without what was read, written or typed."""
    if step.origin is Origin.SCREEN:
        result = without_quotes(brief(step))
    elif step.call.name not in SAYS_LITTLE and step.state not in KEPT:
        result = NOT_SAVED
    else:
        result = without_secrets(step.result)
    return replace(
        step,
        text_before=NOT_SAVED if step.text_before.strip() else "",
        call=ToolCall(step.call.name, _without_contents(step.call, without_secrets)),
        title=safe_title(step.call.name, step.title),
        detail=NOT_SAVED if step.detail else "",
        result=result,
        links=(),
    )


def _without_contents(call: ToolCall, without_secrets: Callable[[str], str]) -> dict[str, Any]:
    def safe(name: str, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        # What is clicked may be a password itself.
        is_harmless = name in HARMLESS and call.name != "click"
        return without_secrets(value) if is_harmless else NOT_SAVED

    return {name: safe(name, value) for name, value in call.arguments.items()}


def safe_title(tool: str, title: str) -> str:
    """Titles may name what is searched, opened or remembered. Only names of files are kept."""
    if tool in SAYS_LITTLE or tool in ("read_file", "search_files") or tool in CONTROLS:
        return without_quotes(title)
    return title.partition(":")[0]


def without_quotes(title: str) -> str:
    return re.sub(r"„[^“]*“", "„…“", title)
