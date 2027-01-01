"""Notes for finding errors: what happened, how long it took, and how it ended.

They are for numbers, fixed names and codes. Never pass on what the user, the model, a file or a
page has written. The log file leaves out such texts anyway, see `storage/log_file.py`.
"""

import logging
from contextvars import ContextVar

log = logging.getLogger("cgd.events")

# The answer that is being worked on. Tasks and threads that are started for it inherit it.
current_task: ContextVar[int | None] = ContextVar("current_task", default=None)

type Value = str | int | float | bool | None


def note(
    event: str,
    *,
    task: int | None = None,
    level: int = logging.INFO,
    error: BaseException | None = None,
    **fields: Value,
) -> None:
    known = {"task": task if task is not None else current_task.get(), **fields}
    log.log(level, event, exc_info=error, extra={"fields": known})
