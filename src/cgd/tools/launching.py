"""Starts several programs at once, so that they load while the first one is read.

Nothing here uses mouse or keyboard: what loads may come to the front at any moment.
"""

import time
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from typing import Annotated

from pydantic import Field

from cgd.domain.errors import ToolError
from cgd.domain.web_apps import WebApp
from cgd.tools.arguments import Arguments
from cgd.tools.desktop import App

AT_ONCE = 3  # programs for each call
LAUNCH_SECONDS = 4  # for all of them together; what takes longer goes on loading


class OpenApps(Arguments):
    """Open two or three applications at the same time, for a task that needs all of them.

    They load in the background. What is open already is used again. Afterwards, work in one after
    the other: check_messages and read_all with app bring the right window or tab to the front.
    """

    names: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=100)]],
        Field(
            min_length=1,
            max_length=AT_ONCE,
            description="In the order in which they are needed, for example WhatsApp and "
            "Google Kalender",
        ),
    ]


class ShowTab(Arguments):
    """Internal step: bring the tab of a web application to the front."""

    service: str


@dataclass(slots=True)
class Launch:
    """One of the applications, and what has become of it."""

    name: str
    app: App | None = None
    service: WebApp | None = None
    state: str = ""  # for the model; empty: it has to be started
    is_failed: bool = False

    def fail(self, why: str) -> None:
        self.state, self.is_failed = f"nicht geöffnet. {why}", True


def start_all(jobs: Sequence[tuple[Sequence[Launch], Callable[[], None]]], seconds: float) -> None:
    """Run all jobs side by side. None can hold up the others for longer than `seconds`."""
    pool = ThreadPoolExecutor(AT_ONCE, thread_name_prefix="launch")
    started: list[tuple[Sequence[Launch], Future[None]]] = [
        (launches, pool.submit(job)) for launches, job in jobs
    ]
    wait([future for _, future in started], timeout=seconds)
    pool.shutdown(wait=False, cancel_futures=True)
    for launches, future in started:
        if future.done() and not future.cancelled() and (error := future.exception()):
            if not isinstance(error, ToolError):
                raise error
            for launch in launches:
                if not launch.state:
                    launch.fail(str(error))


def wait_until(is_met: Callable[[], bool], seconds: float, stops: Callable[[], bool]) -> bool:
    end = time.monotonic() + seconds
    while not (met := is_met()):
        if time.monotonic() > end or stops():
            break
        time.sleep(0.1)
    return met
