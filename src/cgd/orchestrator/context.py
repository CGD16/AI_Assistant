"""Decides what the model sees of a conversation.

Ollama only reuses its cache for an unchanged beginning of the prompt. The context therefore
grows at the end and is shortened rarely and in large steps, instead of a little on every turn.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby

from cgd.domain.errors import RequestError
from cgd.domain.models import Fact, Message, Origin, Step, StepState, Summary, TaskState, Turn

LIST_WINDOWS = "list_windows"
READ_ALL = "read_all"
CHECK_MESSAGES = "check_messages"
COLLECTING = frozenset({READ_ALL, CHECK_MESSAGES})
SEARCH_CONVERSATIONS = "search_conversations"
KEPT_READINGS = 4  # their texts stay while other views follow: three programs, one of them twice
IMAGE_TOKENS = 2000  # images are reduced to a size that needs at most this much
INCOMPLETE = " [Antwort hier abgebrochen]"
WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
LABELS = {
    StepState.WAITING: "Nicht ausgeführt",
    StepState.RUNNING: "Nicht beendet",
    StepState.ERROR: "Fehlgeschlagen",
    StepState.DENIED: "Nicht ausgeführt",
    StepState.UNKNOWN: "Unterbrochen",
    StepState.INTERRUPTED: "Durch Nutzer unterbrochen",
}


@dataclass(frozen=True, slots=True)
class Context:
    messages: tuple[Message, ...]
    omitted_turns: int


def estimate_tokens(text: str) -> int:
    """Deliberately high: German text has about 4.5 characters per token."""
    return len(text.encode()) // 3 + 8


def build_context(
    turns: Sequence[Turn],
    summary: Summary | None,
    question: str,
    asked_at: datetime,
    limit: int,
    facts: Sequence[Fact] = (),
    note: str = "",
) -> Context:
    """`note` is what the program itself says about this question."""
    # Both contain user text, so they must not gain the authority of the system prompt. The
    # memory comes first, because it changes less often than anything that follows.
    head = _memory(facts) + (
        (
            Message("user", f"Zusammenfassung unseres bisherigen Gesprächs:\n{summary.text}"),
            Message("assistant", "Danke, ich knüpfe daran an."),
        )
        if summary
        else ()
    )
    free = limit - cost(head) - cost((asked := _question(question, asked_at, note),))
    if free < 0:
        raise RequestError("Die Nachricht ist zu lang. Bitte teile sie auf.")
    relevant = _relevant(turns, summary)
    kept = _newest_within(relevant, free)
    history = tuple(m for turn in kept for m in _messages(turn))
    return Context((*head, *history, asked), len(relevant) - len(kept))


def _memory(facts: Sequence[Fact]) -> tuple[Message, ...]:
    if not facts:
        return ()
    entries = "\n".join(
        f"[{f.id}] {f.text} (gemerkt am {f.created_at.astimezone():%d.%m.%Y})" for f in facts
    )
    return (
        Message("user", f"Gedächtnis: Das solltest du dir über mich merken.\n{entries}"),
        Message("assistant", "Danke, ich berücksichtige das, wo es passt."),
    )


def turns_to_summarise(
    turns: Sequence[Turn], summary: Summary | None, above: int, keep: int, limit: int
) -> Sequence[Turn]:
    """The older turns, once all turns together exceed `above`; at most `limit` tokens."""
    relevant = _relevant(turns, summary)
    if sum(map(_turn_cost, relevant)) <= above:
        return ()
    recent = max(1, len(_newest_within(relevant, keep)))
    old = relevant[: len(relevant) - recent]
    while old and sum(map(_turn_cost, old)) > limit:
        old = old[:-1]
    return old


def transcript(turns: Sequence[Turn], summary: Summary | None) -> str:
    parts = [f"Bisherige Zusammenfassung:\n{summary.text}"] if summary else []
    for turn in turns:
        for message in _messages(turn):
            if message.content:
                speaker = {"user": "Nutzer", "assistant": "Assistent"}.get(message.role, "Werkzeug")
                parts.append(f"{speaker}: {message.content}")
    return "\n\n".join(parts)


def _relevant(turns: Sequence[Turn], summary: Summary | None) -> Sequence[Turn]:
    """Turns without an answer are left out: the model expects alternating roles."""
    start = summary.up_to_turn if summary else 0
    return [t for t in turns if t.id > start and (t.answer or t.steps)]


def _newest_within(turns: Sequence[Turn], budget: int) -> Sequence[Turn]:
    count = 0
    for turn in reversed(turns):
        budget -= _turn_cost(turn)
        if budget < 0:
            break
        count += 1
    return turns[len(turns) - count :]


def step_messages(steps: Sequence[Step]) -> list[Message]:
    """How the model sees its tool calls, both while it works and in later turns."""
    messages: list[Message] = []
    seen = [step for step in steps if step.origin is Origin.SCREEN]
    views = [step for step in seen if step.call.name != LIST_WINDOWS]
    # A list does not replace the picture before it, but every picture comes with a new list.
    current = [*views[-1:], *(step for step in seen[-1:] if step.call.name == LIST_WINDOWS)]
    # What was collected by scrolling is the work itself, not only the state of the screen.
    readings = [step for step in seen if step.call.name in COLLECTING][-KEPT_READINGS:]
    for _, group in groupby(steps, key=lambda step: step.round):
        calls = list(group)
        messages.append(Message("assistant", calls[0].text_before, tuple(s.call for s in calls)))
        for step in calls:
            prefix = "" if step.state is StepState.OK else f"[{LABELS[step.state]}] "
            suffix = "\n[Der Nutzer hat das später rückgängig gemacht.]" if step.undone else ""
            # What the screen showed earlier is outdated and would lead to wrong clicks.
            is_outdated = step.origin is Origin.SCREEN and not any(step is one for one in current)
            is_kept = any(step is one for one in readings)
            result = brief(step) if is_outdated and not is_kept else step.result
            images = () if is_outdated else step.images
            content = prefix + result + suffix
            messages.append(Message("tool", content, tool_name=step.call.name, images=images))
    return messages


def brief(step: Step) -> str:
    """The result without what is neither saved nor shown: what else was on the screen, and what
    other conversations contain, because deleting one of them must delete all of it."""
    is_brief = step.origin is Origin.SCREEN or step.call.name == SEARCH_CONVERSATIONS
    return step.result.partition("\n")[0] if is_brief else step.result


def _question(text: str, asked_at: datetime, note: str = "") -> Message:
    """The time is part of the message, because a changing system prompt would defeat the cache."""
    at = asked_at.astimezone()
    sent = f"{WEEKDAYS[at.weekday()]}, {at:%d.%m.%Y, %H:%M} Uhr"
    return Message("user", f"{text}\n\n(Gesendet: {sent})" + (f"\n{note}" if note else ""))


def _messages(turn: Turn) -> list[Message]:
    suffix = "" if turn.state is TaskState.COMPLETED else INCOMPLETE
    return [
        _question(turn.question, turn.asked_at),
        *step_messages(turn.steps),
        Message("assistant", turn.answer + suffix),
    ]


def _turn_cost(turn: Turn) -> int:
    return cost(_messages(turn))


def cost(messages: Sequence[Message]) -> int:
    return sum(
        estimate_tokens(m.content)
        + len(m.images) * IMAGE_TOKENS
        + sum(estimate_tokens(c.name + repr(dict(c.arguments))) for c in m.tool_calls)
        for m in messages
    )
