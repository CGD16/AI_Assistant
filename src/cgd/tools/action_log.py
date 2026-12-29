"""A short record of what the assistant did on the desktop, and of what the user approved.

It never contains what was typed.
"""

import json
import logging
import os
import threading
from collections import deque
from datetime import datetime
from pathlib import Path

MAX_BYTES = 500_000

log = logging.getLogger(__name__)


class ActionLog:
    def __init__(self, file: Path):
        self._file = file
        self._lock = threading.Lock()

    def add(self, action: str, app: str, outcome: str, source: str = "", cause: str = "") -> None:
        entry = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "action": action[:200],
            "app": app[:300],
            "outcome": outcome,
        }
        if source:
            entry["source"] = source
        if cause:
            entry["cause"] = cause[:400]
        with self._lock:
            try:
                if self._file.is_file() and self._file.stat().st_size > MAX_BYTES:
                    self._file.replace(self._file.with_suffix(".old"))
                flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
                with os.fdopen(os.open(self._file, flags, 0o600), "a", encoding="utf-8") as file:
                    file.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError as e:
                log.warning("An action was not recorded: %s", e)

    def latest(self, count: int) -> list[dict[str, str]]:
        """The newest first."""
        try:
            with self._file.open(encoding="utf-8") as file:
                lines = deque(file, count)
        except OSError:
            return []
        return [json.loads(line) for line in reversed(lines)]
