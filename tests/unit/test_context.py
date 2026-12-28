from datetime import UTC, datetime

import pytest

from cgd.domain.errors import RequestError
from cgd.domain.models import Message, Summary, TaskState, Turn
from cgd.orchestrator.context import (
    INCOMPLETE,
    build_context,
    estimate_tokens,
    turns_to_summarise,
)

NOW = datetime(2026, 12, 28, 16, 53, tzinfo=UTC)


def turn(i: int, answer: str = "A" * 300, state: TaskState = TaskState.COMPLETED) -> Turn:
    return Turn(i, f"F{i}", answer, state, NOW)


TURNS = [turn(i) for i in range(1, 11)]  # about 117 tokens each


def first_line(message: Message) -> str:
    return message.content.partition("\n")[0]


def test_model_sees_when_a_question_was_asked():
    local = NOW.astimezone()
    message = build_context([], None, "neu", NOW, 1000).messages[0]
    weekday = {28: "Montag", 29: "Dienstag"}[local.day]
    assert message.content == f"neu\n\n(Gesendet: {weekday}, {local:%d.%m.%Y, %H:%M} Uhr)"


def test_prefix_is_identical_from_turn_to_turn():
    first = build_context(TURNS[:4], None, "x", NOW, 10_000).messages[:-1]
    assert build_context(TURNS[:5], None, "y", NOW, 10_000).messages[: len(first)] == first


def test_summary_replaces_older_turns():
    messages = build_context(TURNS, Summary(8, "Kurzfassung"), "neu", NOW, 10_000).messages
    assert "Kurzfassung" in messages[0].content
    assert [first_line(m) for m in messages if m.role == "user"][1:] == ["F9", "F10", "neu"]


def test_drops_oldest_turns_when_nothing_else_helps():
    context = build_context(TURNS, None, "neu", NOW, 440)
    assert context.omitted_turns == 7
    assert first_line(context.messages[0]) == "F8"


def test_rejects_a_question_that_cannot_fit():
    with pytest.raises(RequestError):
        build_context([], None, "x" * 5000, NOW, 1000)


def test_skips_unanswered_and_marks_interrupted_turns():
    turns = [turn(1, "", TaskState.FAILED), turn(2, "halb", TaskState.CANCELLED)]
    first, answer, last = build_context(turns, None, "neu", NOW, 1000).messages
    assert (first_line(first), first_line(last)) == ("F2", "neu")
    assert answer == Message("assistant", "halb" + INCOMPLETE)


def test_summarises_only_long_sessions_and_keeps_recent_turns():
    def ids(above: int, keep: int, limit: int = 10_000, summary: Summary | None = None):
        return [t.id for t in turns_to_summarise(TURNS, summary, above, keep, limit)]

    assert ids(above=2000, keep=300) == []
    assert ids(above=1000, keep=300) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert ids(above=1000, keep=0) == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    assert ids(above=1000, keep=300, limit=270) == [1, 2]
    assert ids(above=500, keep=300, summary=Summary(5, "s")) == [6, 7, 8]


def test_estimate_is_not_below_real_counts():
    # Measured with qwen3.5:27b: 22,844 tokens including the question.
    sentence = (
        "Der Server meldet um zwölf Uhr einen Statuswert, der geprüft und protokolliert wird. "
    )
    assert estimate_tokens(sentence * 1200) > 22_844
