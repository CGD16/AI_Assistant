"""Saves runs and compares them, without reading more into a difference than there is."""

import json
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from random import Random
from typing import Any

from assistant import Outcome

CHANCE = 0.05  # below it, a difference is hardly one
ROUNDS = 4000


@dataclass(frozen=True, slots=True)
class Run:
    name: str  # when it was started
    commit: str
    model: str
    setup: str  # stands for everything that the model is told: prompts, tools and its settings
    outcomes: tuple[Outcome, ...] = ()

    @property
    def tasks(self) -> set[str]:
        return {o.task for o in self.outcomes}

    def only(self, tasks: Collection[str]) -> "Run":
        return replace(self, outcomes=tuple(o for o in self.outcomes if o.task in tasks))

    def attempts(self) -> dict[str, list[bool]]:
        """Which attempts at each task have solved it."""
        tries: dict[str, list[bool]] = defaultdict(list)
        for outcome in self.outcomes:
            tries[outcome.task].append(outcome.is_solved)
        return dict(tries)

    def save(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{self.name}.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=1), "utf-8")
        temporary.replace(path)
        return path


def load(path: Path) -> Run:
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    lists = "missed", "answers", "calls"
    outcomes = (Outcome(**o | {key: tuple(o[key]) for key in lists}) for o in data.pop("outcomes"))
    return Run(**data, outcomes=tuple(outcomes))


def saved(folder: Path) -> list[Run]:
    """The oldest first. What cannot be read is from another version and left out."""
    runs: list[Run] = []
    for path in sorted(folder.glob("*.json")):
        try:
            runs.append(load(path))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return runs


def earlier(runs: Sequence[Run], tasks: Collection[str]) -> Run | None:
    """The newest run with all of these tasks."""
    return next((run for run in reversed(runs) if run.tasks >= set(tasks)), None)


@dataclass(frozen=True, slots=True)
class Comparison:
    better: list[str]
    worse: list[str]
    change: float  # how many tasks more are solved, on average
    chance: float  # of such a clear difference although nothing has become better or worse


def compare(old: Run, new: Run) -> Comparison:
    """A permutation test on the tasks of both runs: without a real change, it would not matter
    which attempts at a task belong to which run. This also holds if one run has more of them."""
    before, now = old.attempts(), new.attempts()
    common = sorted(before.keys() & now.keys())
    pairs = [(before[t], now[t]) for t in common]
    changes = [_share(n) - _share(b) for b, n in pairs]
    # What came out the same every time stays the same, however it is dealt.
    open_ones = [(b + n, len(b)) for b, n in pairs if len({*b, *n}) > 1]
    dice, hits = Random(0), 0
    for _ in range(ROUNDS):
        total = 0.0
        for results, count in open_ones:
            dealt = dice.sample(results, len(results))
            total += _share(dealt[count:]) - _share(dealt[:count])
        hits += abs(total) >= abs(sum(changes)) - 1e-9
    return Comparison(
        [t for t, change in zip(common, changes, strict=True) if change > 0],
        [t for t, change in zip(common, changes, strict=True) if change < 0],
        sum(changes),
        hits / ROUNDS,
    )


def _share(solved: Sequence[bool]) -> float:
    return sum(solved) / len(solved)


def _totals(outcomes: Iterable[Outcome]) -> str:
    found = list(outcomes)
    solved, count = sum(o.is_solved for o in found), len(found)
    seconds = sum(o.seconds for o in found) / count
    steps = sum(o.steps for o in found) / count
    share = f"{100 * solved / count:.0f} %"
    return f"{solved:>3} von {count:<3} {share:>5}   {seconds:5.1f} s   {steps:4.1f} Schritte"


def summary(run: Run, areas: dict[str, str]) -> str:
    """`areas` by task."""
    by_area: dict[str, list[Outcome]] = defaultdict(list)
    for outcome in run.outcomes:
        by_area[areas.get(outcome.task, "Andere")].append(outcome)
    lines = [f"{area:<12}{_totals(found)}" for area, found in by_area.items()]
    return "\n".join([*lines, f"{'Gesamt':<12}{_totals(run.outcomes)}"])


def verdict(old: Run, new: Run) -> str:
    tasks = old.tasks & new.tasks
    if not tasks:
        return f"Der Lauf {old.name} hat keine dieser Aufgaben."
    found = compare(old, new)
    lines = [
        f"Vergleich mit {old.name} ({old.commit}, {old.model}), {len(tasks)} gemeinsame Aufgaben",
        f"{'vorher':<12}{_totals(old.only(tasks).outcomes)}",
        f"{'jetzt':<12}{_totals(new.only(tasks).outcomes)}",
    ]
    if found.better:
        lines.append(f"Besser:     {', '.join(found.better)}")
    if found.worse:
        lines.append(f"Schlechter: {', '.join(found.worse)}")
    if old.setup == new.setup:
        lines.append(
            "Prompts, Werkzeugbeschreibungen und Modell sind gleich. Was sich unterscheidet, "
            "ist Zufall oder kommt vom übrigen Code."
        )
    if not found.better and not found.worse:
        lines.append("Bei den gelösten Aufgaben gibt es keinen Unterschied.")
    elif found.chance < CHANCE:
        word = "besser" if found.change > 0 else "schlechter"
        lines.append(f"CGD arbeitet messbar {word} (Zufall: {100 * found.chance:.0f} %).")
    else:
        lines.append(
            f"Das kann Zufall sein ({100 * found.chance:.0f} %). Genauer wird es mit mehr "
            "Versuchen, zum Beispiel --repeat 5."
        )
    return "\n".join(lines)
