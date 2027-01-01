"""Deletes conversations a few seconds after the user said so, which leaves time to undo it."""

import asyncio
import logging
from dataclasses import dataclass

from cgd.domain.errors import RequestError, StorageError, ToolError
from cgd.orchestrator.service import Orchestrator
from cgd.tools.attachments import Attachments

log = logging.getLogger(__name__)


@dataclass(slots=True)
class _Waiting:
    timer: asyncio.TimerHandle
    with_files: bool = False


class Trash:
    def __init__(self, orchestrator: Orchestrator, attachments: Attachments, seconds: float):
        self._orchestrator = orchestrator
        self._attachments = attachments
        self._seconds = seconds
        self._waiting: dict[int, _Waiting] = {}

    def start(self) -> None:
        """After a crash, what was deleted before it must not stay on the disk."""
        try:
            for session_id in self._orchestrator.trashed():
                self._delete(session_id)
        except StorageError as e:
            log.warning("Deleted conversations remain until the next start: %s", e)

    def close(self) -> None:
        for session_id in list(self._waiting):
            self._purge(session_id)

    def put(self, session_id: int) -> list[str]:
        """Hide a conversation until it is deleted, and return the copies of files added to it."""
        names = self._attachments.named_in(self._orchestrator.questions(session_id))
        if session_id not in self._waiting:
            self._orchestrator.trash(session_id)
            loop = asyncio.get_running_loop()
            timer = loop.call_later(self._seconds, self._purge, session_id)
            self._waiting[session_id] = _Waiting(timer)
        return names

    def choose_files(self, session_id: int, with_files: bool) -> None:
        self._get(session_id).with_files = with_files

    def restore(self, session_id: int) -> None:
        self._get(session_id).timer.cancel()
        self._orchestrator.restore(session_id)
        del self._waiting[session_id]

    def _get(self, session_id: int) -> _Waiting:
        if session_id not in self._waiting:
            raise RequestError("Das Gespräch ist schon endgültig gelöscht.")
        return self._waiting[session_id]

    def _purge(self, session_id: int) -> None:
        waiting = self._waiting.pop(session_id)
        waiting.timer.cancel()
        self._delete(session_id, with_files=waiting.with_files)

    def _delete(self, session_id: int, *, with_files: bool = False) -> None:
        try:
            questions = self._orchestrator.questions(session_id)
            self._orchestrator.delete(session_id)
            for name in self._attachments.named_in(questions) if with_files else []:
                self._attachments.delete(name)
        except (RequestError, StorageError, ToolError) as e:
            log.warning("Conversation %s was not deleted completely: %s", session_id, e)
