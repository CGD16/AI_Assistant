"""Measures how well the real model solves fixed tasks: uv run tests/evals/run.py

Everything happens in a simulated world. The programs, files, chats and settings of the user are
neither read nor changed. Only the settings of the model are theirs.
"""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from assistant import Outcome, attempt
from report import Run, earlier, saved, summary, verdict
from tasks import TASKS

from cgd.app import prompt, text_embedder
from cgd.config import Settings
from cgd.domain.models import Profile
from cgd.llm.ollama import OllamaModel
from cgd.tools.registry import TOOLS

ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    parser = argparse.ArgumentParser(description="Feste Testaufgaben für das Modell")
    parser.add_argument("tasks", nargs="*", help="Namen von Aufgaben oder Bereichen; sonst alle")
    parser.add_argument("--repeat", type=int, default=1, help="jede Aufgabe so oft lösen")
    parser.add_argument("--against", help="Name des Laufs für den Vergleich; sonst der letzte")
    parser.add_argument("--list", action="store_true", help="Aufgaben und frühere Läufe zeigen")
    parser.add_argument("--show", action="store_true", help="auch Antworten und Schritte zeigen")
    options = parser.parse_args()

    settings = Settings()
    folder = settings.data_dir.expanduser() / "evals"
    runs = saved(folder)
    if options.list:
        _list(runs)
        return
    wanted = {name.casefold() for name in options.tasks}
    known = {n for t in TASKS for n in (t.name, t.area.casefold())}
    if unknown := wanted - known:
        sys.exit(f"Unbekannt: {', '.join(sorted(unknown))}. Alle Namen zeigt --list.")
    chosen = [t for t in TASKS if not wanted or wanted & {t.name, t.area.casefold()}]
    old = earlier(runs, {t.name for t in chosen})
    if options.against:
        old = next((r for r in runs if r.name == options.against), None)
        if old is None:
            sys.exit(f"Den Lauf {options.against} gibt es nicht. Alle Läufe zeigt --list.")

    now = f"{datetime.now():%Y-%m-%d_%H-%M-%S}"
    run = Run(now, _commit(), settings.model, _setup(settings))
    print(f"{len(chosen)} Aufgaben mit {settings.model}. Abbrechen mit Strg+C.\n", flush=True)
    outcomes: list[Outcome] = []
    names = [t.name for t in chosen for _ in range(max(1, options.repeat))]
    try:
        asyncio.run(_solve(names, settings, outcomes, options.show))
    except KeyboardInterrupt:
        print("\nAbgebrochen. Was fertig ist, zählt.")
    if not outcomes:
        return
    run = Run(run.name, run.commit, run.model, run.setup, tuple(outcomes))
    path = run.save(folder)
    print(f"\n{summary(run, {t.name: t.area for t in TASKS})}\n")
    print(verdict(old, run) if old else "Das ist der erste Lauf mit diesen Aufgaben.")
    print(f"\nAntworten und Schritte: {path}")


async def _solve(
    names: list[str], settings: Settings, outcomes: list[Outcome], shows_all: bool
) -> None:
    tasks = {t.name: t for t in TASKS}
    model, embedder = OllamaModel(settings), text_embedder(settings)
    try:
        await model.prepare()  # otherwise, the first task would pay for loading it
        if await model.gpu_share() is None:
            sys.exit(f"Ollama oder das Modell {settings.model} ist nicht erreichbar.")
        for name in names:
            outcome = await attempt(tasks[name], model, embedder, settings)
            outcomes.append(outcome)
            mark = "✓" if outcome.is_solved else "✗"
            print(f"{mark} {name:<22}{outcome.seconds:6.1f} s  {outcome.steps:>2} Schritte")
            for missed in outcome.missed:
                print(f"    {missed}")
            if shows_all:
                for line in (*outcome.calls, *(f"Antwort: {a}" for a in outcome.answers)):
                    print(f"    {line.replace(chr(10), ' / ')}")
            sys.stdout.flush()
    finally:
        await model.aclose()


def _list(runs: list[Run]) -> None:
    for task in TASKS:
        print(f"{task.area:<12}{task.name:<22}{task.messages[0]}")
    print("\nFrühere Läufe:" if runs else "\nNoch kein Lauf.")
    for run in runs:
        solved = sum(o.is_solved for o in run.outcomes)
        print(f"{run.name}  {solved:>3} von {len(run.outcomes):<3}  {run.commit:<9} {run.model}")


def _commit() -> str:
    """With a plus if files were changed since then."""

    def git(*command: str) -> str:
        done = subprocess.run(["git", "-C", ROOT, *command], capture_output=True, text=True)
        return done.stdout.strip()

    changed = git("status", "--porcelain", "--", "src")
    return (git("rev-parse", "--short", "HEAD") or "?") + ("+" if changed else "")


def _setup(settings: Settings) -> str:
    """The same as long as the model is told and asked the same way."""
    told = {
        "prompts": [prompt(name) for name in ("system", "summarise")],
        "tools": {name: kind.model_json_schema() for name, kind in TOOLS.items()},
        "model": [settings.model, settings.context_tokens],
        "profiles": [settings.profile(p).model_dump() for p in Profile],
    }
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode()).hexdigest()[:12]


if __name__ == "__main__":
    main()
