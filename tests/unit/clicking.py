"""What a careful model gives with a click, for tests that are about something else."""

from typing import Any

from cgd.tools.control import ControlTools


def complete(tools: ControlTools, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Add the newest view, the text behind a number, and a goal, unless a test gives them."""
    if tool != "click":
        return arguments
    view = tools._view  # pyright: ignore[reportPrivateUsage]
    number: int = arguments.get("number", 0)
    items = view.items if view else ()
    label = items[number - 1].text if 0 < number <= len(items) else "Ziel"
    target = arguments.get("target", label)
    snapshot = max(1, tools._snapshot)  # pyright: ignore[reportPrivateUsage]
    return {"view": snapshot, "goal": f"{target} öffnen"[:100], "target": target, **arguments}
