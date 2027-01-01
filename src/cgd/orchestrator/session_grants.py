"""Keeps what the user has opened for a session, and what may only be known as long as it lasts.

Everything here is only in memory. The database never gets the contents, not even meanwhile.
"""

import asyncio
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from cgd.domain.grants import Grant
from cgd.domain.models import Origin, Step, StepState, ToolCall, Turn
from cgd.domain.ports import Journal
from cgd.orchestrator.context import brief

NAME = "Sitzungs-Freigabe für sensible Daten"
PROJECT = "Projekt-Freigabe"
NOT_SAVED = "[Sensible Daten, nicht gespeichert]"
ANSWER_NOT_SAVED = "[Antwort mit sensiblen Daten, nicht gespeichert]"
# Arguments that say where something happened, not what it contained.
HARMLESS = frozenset({"path", "paths", "source", "target", "app", "name", "then_press", "keys"})
# Their results only name files, or that something has worked.
SAYS_LITTLE = frozenset(
    {
        "write_file", "edit_file", "create_folder", "copy_file", "move_path", "delete_paths",
        "list_directory", "open_app", "open_apps", "open_file",
    }
)  # fmt: skip
# Their titles only name keys and programs, and quote what is clicked.
CONTROLS = frozenset(
    {
        "look_at_screen", "click", "scroll", "read_all", "press_keys", "type_text",
        "enter_password", "switch_to_app", "close_app", "list_windows", "focus_window",
        "arrange_windows", "maximize_window", "window_button", "drag", "check_messages",
        "open_settings",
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
    undos: list[Step] = field(default_factory=list[Step])  # with backups of credentials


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

    def start(self, session_id: int, grant: Grant, minutes: float | None = None) -> OpenGrant:
        """A new statement of the user replaces the one before, but reading and working in a
        project can be open together. Then both end with the one that ends first."""
        before = self._open.get(session_id)
        if before and before.timer:
            before.timer.cancel()
        is_joined = False
        if before and grant.project and before.grant.is_reading:
            grant, is_joined = before.grant.with_project(grant.project), True
        elif before and before.grant.project and not grant.project:
            grant, is_joined = grant.with_project(before.grant.project), True
        minutes = self._minutes if minutes is None else minutes
        now = datetime.now().astimezone()
        ends = [now + timedelta(minutes=minutes)] if minutes else []
        if is_joined and before and before.until:
            ends.append(before.until)
        opened = OpenGrant(grant, min(ends, default=None), before.turns if before else {})
        opened.undos = before.undos if before else []
        if opened.until:
            opened.timer = asyncio.get_running_loop().call_later(
                (opened.until - now).total_seconds(), self.end, session_id, "Zeit abgelaufen"
            )
        self._open[session_id] = opened
        self._journal.add(f"{_name(grant)}: {grant.label}", "CGD", "vom Nutzer erteilt")
        return opened

    def end(self, session_id: int, reason: str) -> None:
        if (opened := self._open.pop(session_id, None)) is None:
            return
        if opened.timer:
            opened.timer.cancel()
        self._journal.add(_name(opened.grant), "CGD", f"beendet: {reason}")
        self._ended(session_id, opened)
        opened.turns.clear()

    def record(self, tool: str, title: str) -> None:
        self._journal.add(safe_title(tool, title), "CGD", "durch Sitzungs-Freigabe erlaubt")

    def record_use(self, title: str, names: Sequence[str], outcome: str) -> None:
        """What a step in a project had to do with credentials. Only ever their names."""
        used = f" [{', '.join(names)}, Werte verborgen]" if names else ""
        self._journal.add(f"{without_quotes(title)}{used}", "CGD", outcome)


def _name(grant: Grant) -> str:
    return PROJECT if grant.project else NAME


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
        is_harmless = name in HARMLESS and call.name not in ("click", "drag")
        return without_secrets(value) if is_harmless else NOT_SAVED

    return {name: safe(name, value) for name, value in call.arguments.items()}


def safe_title(tool: str, title: str) -> str:
    """Titles may name what is searched, opened or remembered. Only names of files are kept."""
    if tool in SAYS_LITTLE or tool in ("read_file", "search_files") or tool in CONTROLS:
        return without_quotes(title)
    return title.partition(":")[0]


def without_quotes(title: str) -> str:
    return re.sub(r"„[^“]*“", "„…“", title)
