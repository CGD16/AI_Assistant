"""The log file: one JSON object per line, without anything that somebody has written.

Messages of errors can quote files, questions or addresses. Therefore only the kind of an error
and the lines of code are saved, and of other texts only their length.
"""

import json
import logging
import os
import re
import threading
import traceback
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from cgd.domain.telemetry import current_task

MAX_BYTES, OLD_FILES = 2_000_000, 4
NAME = "cgd.jsonl"
# Names of tools, states, models and codes. Sentences, addresses and paths do not fit.
IDENTIFIER = re.compile(r"[A-Za-z_][\w.:-]{0,59}")

log = logging.getLogger(__name__)


class LogFile(RotatingFileHandler):
    """Only the user may read it."""

    def __init__(self, folder: Path):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        super().__init__(folder / NAME, "a", MAX_BYTES, OLD_FILES, "utf-8")
        self.setFormatter(_Json())

    def _open(self) -> Any:
        def private(path: str, flags: int) -> int:
            return os.open(path, flags, 0o600)

        return open(self.baseFilename, self.mode, encoding=self.encoding, opener=private)


class _Json(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, Any] = {
            "time": datetime.fromtimestamp(record.created)
            .astimezone()
            .isoformat("T", "milliseconds"),
            "level": record.levelname.lower(),
        }
        fields: dict[str, Any] | None = getattr(record, "fields", None)
        if fields is not None:
            entry["event"] = record.msg
            entry |= {k: _named(v) for k, v in fields.items() if v is not None}
        else:
            # The pattern of a message is part of the code, what is filled in is not.
            entry |= {"event": "message", "source": record.name, "message": _pattern(record)}
            if isinstance(record.args, tuple) and record.args:
                entry["values"] = [_without_text(v) for v in record.args]
        if "task" not in entry and (task := current_task.get()) is not None:
            entry["task"] = task
        if record.exc_info and (error := record.exc_info[1]):
            entry["error"] = kind_of(error)
            entry["at"] = _places(error)
        return json.dumps(entry, ensure_ascii=False)


def _pattern(record: logging.LogRecord) -> str:
    """Other libraries may have filled in the message themselves."""
    text = str(record.msg)
    is_own = record.name.partition(".")[0] in ("cgd", "uvicorn")
    return text[:200] if is_own or record.args else _without_text(text)


def _named(value: Any) -> Any:
    is_name = isinstance(value, str) and IDENTIFIER.fullmatch(value)
    return str(value) if is_name else _without_text(value)


def _without_text(value: Any) -> Any:
    if value is None or isinstance(value, bool | int):
        return value
    if isinstance(value, float):
        return round(value, 3)
    if isinstance(value, BaseException):
        return kind_of(value)
    return f"({len(str(value))} Zeichen)"


def kind_of(error: BaseException) -> str:
    kind = type(error).__name__
    code = getattr(error, "code", None) or getattr(error, "errno", None)
    is_known = isinstance(code, int) or (isinstance(code, str) and IDENTIFIER.fullmatch(code))
    return f"{kind} [{code}]" if is_known else kind


def _places(error: BaseException) -> list[str]:
    """From the call to the error, and what has caused it, without the lines themselves."""
    places: list[str] = []
    seen: set[int] = set()
    now: BaseException | None = error
    while now is not None and id(now) not in seen:
        seen.add(id(now))
        if now is not error:
            places.append(f"verursacht durch {kind_of(now)}")
        frames = traceback.extract_tb(now.__traceback__)[-12:]
        places += [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in frames]
        now = now.__cause__ or (None if now.__suppress_context__ else now.__context__)
    return places


@contextmanager
def logging_to(folder: Path) -> Generator[None]:
    """Without a file, CGD works as well, so that a full disk does not stop it."""
    try:
        file = LogFile(folder)
    except OSError as e:
        log.warning("There is no log file: %s", e)
        yield
        return
    events = logging.getLogger("cgd.events")
    usual, threads = events.level, threading.excepthook

    def note_thread(failed: threading.ExceptHookArgs) -> None:
        if failed.exc_value and failed.exc_type is not SystemExit:
            error = failed.exc_type, failed.exc_value, failed.exc_traceback
            log.error("A thread has failed.", exc_info=error)
        threads(failed)

    # The web server does not pass its messages on.
    loggers = logging.getLogger(), logging.getLogger("uvicorn")
    for logger in loggers:
        logger.addHandler(file)
    events.setLevel(logging.INFO)
    threading.excepthook = note_thread
    try:
        yield
    finally:
        threading.excepthook = threads
        events.setLevel(usual)
        for logger in loggers:
            logger.removeHandler(file)
        file.close()


def entries(folder: Path) -> Iterator[dict[str, Any]]:
    """Everything that is saved, the oldest first."""
    for number in range(OLD_FILES, -1, -1):
        path = folder / (f"{NAME}.{number}" if number else NAME)
        try:
            with path.open(encoding="utf-8", errors="replace") as file:
                for line in file:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue  # cut off when the computer was switched off
                    if isinstance(entry, dict):
                        yield entry
        except FileNotFoundError:
            continue
