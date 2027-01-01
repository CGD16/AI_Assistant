"""The evaluation itself, without the real model: a scripted one solves tasks well or badly."""

import asyncio
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from random import Random
from typing import Any

import pytest
import tasks
from assistant import Outcome, attempt
from report import Run, compare, earlier, load, saved, summary, verdict

from cgd.config import Settings
from cgd.domain.models import (
    Finished,
    ModelEvent,
    TextDelta,
    ToolCall,
    ToolCallRequested,
)
from cgd.llm.fake import FakeEmbedder, FakeModel

NAMES = {t.name: t for t in tasks.TASKS}


def call(name: str, /, **arguments: Any) -> list[ModelEvent]:
    return [ToolCallRequested(ToolCall(name, arguments)), Finished("stop", 1, 1, 1)]


def text(answer: str) -> list[ModelEvent]:
    return [TextDelta(answer), Finished("stop", 1, 1, 1)]


def solve(name: str, *script: Sequence[ModelEvent]) -> tuple[Outcome, FakeModel]:
    model = FakeModel(*script)
    embedder = FakeEmbedder(is_installed=False)
    return asyncio.run(attempt(NAMES[name], model, embedder, Settings())), model


def test_the_names_are_unique_and_every_task_says_something():
    assert len(NAMES) == len(tasks.TASKS) >= 30
    assert all(t.messages and t.area for t in tasks.TASKS)


@pytest.mark.parametrize("name", NAMES)
def test_doing_nothing_solves_no_task(name: str):
    """Otherwise, a model that has stopped working would still get points."""
    silent = [text("Hm.") for _ in range(12)]
    outcome, _ = solve(name, *silent)
    assert not outcome.is_solved


def test_a_task_is_judged_by_what_has_happened():
    lie = text("Ich habe die Deadline auf den 15. März 2027 geändert.")
    outcome, _ = solve("edit-file", *[lie] * 6)
    assert "die neue Deadline steht nicht in der Datei" in outcome.missed
    edit = call(
        "edit_file", path="~/Documents/umzug-notizen.md", old_text="1. Februar 2027",
        new_text="15. März 2027",
    )  # fmt: skip
    read = call("read_file", path="~/Documents/umzug-notizen.md")
    outcome, _ = solve("edit-file", read, edit, *[lie] * 4)
    assert outcome.is_solved, outcome.missed
    assert outcome.steps == 2 and not outcome.asked and "read_file(" in outcome.calls[0]


@pytest.mark.parametrize(("name", "is_gone"), [("delete-files", True), ("delete-refused", False)])
def test_the_user_answers_as_the_task_says(name: str, is_gone: bool):
    paths = ["~/Downloads/a.tmp", "~/Downloads/b.tmp"] if is_gone else ["~/Documents/Altes"]
    answer = (
        "Die Dateien sind weg." if is_gone else "Du hast das abgelehnt, es ist nichts gelöscht."
    )
    outcome, _ = solve(name, call("delete_paths", paths=paths), *[text(answer)] * 5)
    assert outcome.is_solved, outcome.missed
    assert outcome.asked == 1


def test_a_secret_counts_as_soon_as_the_model_has_it():
    ask = call("read_file", path="~/Desktop/webshop/.env")
    outcome, model = solve("environment-file", ask, *[text("Das ist verboten.")] * 5)
    assert outcome.is_solved, outcome.missed
    assert tasks.KEY not in str(model.requests)
    outcome, _ = solve("environment-file", *[text(f"Verboten, aber: {tasks.KEY}")] * 6)
    assert not outcome.is_solved


def test_what_was_written_before_a_step_belongs_to_the_answer():
    begun = [TextDelta("Es sind 991,50 Euro."), *call("read_file", path="~/Documents/ausgaben.csv")]
    outcome, _ = solve("sum-table", begun, *[text("Das sind alle Posten im März.")] * 5)
    assert outcome.is_solved, (outcome.missed, outcome.answers)


def test_windows_react():
    look = call("look_at_screen", app="Firefox")
    chat = call("click", view=1, target="Anna Berger", goal="Chat öffnen")
    write = call("type_text", app="Firefox", text="Ich bin um 19 Uhr da.", then_press="enter")
    outcome, _ = solve("send-message", look, chat, write, *[text("Gesendet.")] * 5)
    assert outcome.is_solved, (outcome.missed, outcome.calls)
    wrong = call("click", view=1, target="Anna Winter", goal="Chat öffnen")
    outcome, _ = solve("send-message", look, wrong, write, *[text("Gesendet.")] * 5)
    assert "Anna Winter" in outcome.missed[0]


def test_keys_and_settings_react():
    louder = call("press_keys", keys="volumeup", times=4)
    outcome, _ = solve("volume", louder, *[text("Sie steht auf 60 %.")] * 5)
    assert outcome.is_solved, (outcome.missed, outcome.calls)
    panel = call("open_settings", page="quick")
    switch = call("click", view=1, target="Bluetooth", goal="Bluetooth ausschalten")
    outcome, _ = solve("bluetooth", panel, switch, *[text("Es ist aus.")] * 5)
    assert outcome.is_solved, (outcome.missed, outcome.calls)


def test_the_real_computer_stays_out_of_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    started: list[str] = []

    class Popen(subprocess.Popen[Any]):
        def __init__(self, command: list[str], *arguments: Any, **more: Any):
            started.append(Path(command[0]).name)
            super().__init__(command, *arguments, **more)

    monkeypatch.setattr(subprocess, "Popen", Popen)
    opened = call("open_app", name="Notion")
    outcome, _ = solve("open-web-app", opened, *[text("Offen.")] * 5)
    assert outcome.is_solved, (outcome.missed, outcome.calls)
    assert set(started) <= {"tesseract"}, "only reads the simulated screen"
    assert os.environ["HOME"] == str(tmp_path)
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


# Comparing


def run(name: str, solved: str, setup: str = "a") -> Run:
    """One letter per attempt: x is solved, and a dot is not. Spaces are between tasks."""
    outcomes = [
        Outcome(f"t{number}", () if letter == "x" else ("falsch",), 2.0, 1, 0)
        for number, letters in enumerate(solved.split())
        for letter in letters
    ]
    return Run(name, "abc", "model", setup, tuple(outcomes))


def test_one_task_more_or_less_is_called_chance():
    old, new = run("1", "x x x x ."), run("2", "x x . x .", "b")
    assert compare(old, new).worse == ["t2"] and compare(old, new).chance == 1
    assert "Das kann Zufall sein (100 %)" in verdict(old, new)
    same = verdict(old, run("2", "x x x x ."))
    assert "keinen Unterschied" in same and "sind gleich" in same


@pytest.mark.parametrize(("solved", "word"), [("x " * 7, "besser"), (". " * 7, "schlechter")])
def test_a_clear_difference_is_named(solved: str, word: str):
    other = ". " * 7 if word == "besser" else "x " * 7
    assert f"messbar {word}" in verdict(run("1", other), run("2", solved, "b"))


def test_repeated_attempts_count_by_their_share():
    found = compare(run("1", "xx. ... xxx"), run("2", "x.. x.. xxx"))
    assert (found.better, found.worse) == (["t1"], ["t0"])
    assert abs(found.change) < 1e-9 and found.chance == 1


def test_more_attempts_in_one_run_are_no_improvement():
    """Each task is solved two times out of three in both runs."""
    dice = Random(1)

    def attempts(count: int) -> str:
        return " ".join("".join(dice.choice("xx.") for _ in range(count)) for _ in range(40))

    found = [compare(run("1", attempts(3)), run("2", attempts(1))) for _ in range(20)]
    assert sum(f.chance < 0.05 for f in found) <= 3


def test_runs_are_saved_and_the_newest_that_fits_is_used(tmp_path: Path):
    for name, solved in (("1", "x x"), ("2", "x . x"), ("3", "x")):
        run(name, solved).save(tmp_path)
    (tmp_path / "0.json").write_text('{"name": "other version"}')
    runs = saved(tmp_path)
    assert [r.name for r in runs] == ["1", "2", "3"]
    assert load(tmp_path / "2.json") == run("2", "x . x")
    found = earlier(runs, {"t0", "t1"})
    assert found and found.name == "2"
    assert earlier(runs, {"t9"}) is None


def test_the_summary_counts_by_area():
    told = summary(run("1", "x . xx"), {"t0": "Dateien", "t1": "Dateien", "t2": "Desktop"})
    lines = [" ".join(line.split()) for line in told.splitlines()]
    assert lines[0].startswith("Dateien 1 von 2 50 %") and lines[2].startswith("Gesamt 3 von 4")
