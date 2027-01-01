"""Notifications of the desktop. They are for the user only, and CGD never reads them."""

import html
import logging
import subprocess
from importlib.resources import files

log = logging.getLogger(__name__)


def notify(title: str, text: str, replaces: int = 0) -> int:
    """Show a notification, or put it in the place of an earlier one. Returns its number, or 0
    if the desktop did not take it: the window of CGD shows the same."""
    command = ["notify-send", "--print-id", "--app-name=CGD"]
    command.append(f"--icon={files('cgd').joinpath('web/icon.svg')}")
    if replaces:
        command.append(f"--replace-id={replaces}")
    try:
        done = subprocess.run(
            [*command, "--", title, html.escape(text, quote=False)],
            capture_output=True, text=True, timeout=5, check=True,
        )  # fmt: skip
        return int(done.stdout.strip() or 0)
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("The desktop did not show a notification: %s", type(e).__name__)
        return 0
