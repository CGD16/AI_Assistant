"""Shows in the terminal what the log file says about an answer: python cgd.py trace"""

from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

type Entry = dict[str, Any]

STATES = {"completed": "fertig", "failed": "gescheitert", "cancelled": "abgebrochen"}
OUTCOMES = {
    "ok": "erledigt", "error": "Fehler", "denied": "abgelehnt", "interrupted": "unterbrochen",
    "stop": "", "length": "am Längenlimit", "stopped": "angehalten", "deny": "nicht erlaubt",
    "ask": "fragt nach", "once": "erlaubt", "task": "für die Aufgabe erlaubt",
    "session": "für die Sitzung erlaubt", "enable": "Plugin eingeschaltet",
    "expired": "ohne Antwort abgelaufen", "preempted": "von einer Frage verdrängt",
}  # fmt: skip
DETAILS = {
    "queue_s": "Warten auf die GPU", "load_s": "Modell laden", "read_s": "Lesen",
    "first_s": "erste Ausgabe nach",
}  # fmt: skip
SHORT = 0.1  # seconds; what took less is not worth a word


def answers(entries: Iterable[Entry]) -> dict[int, list[Entry]]:
    """The entries by answer, the oldest first. Only the newest answer with a number counts."""
    found: dict[int, list[Entry]] = {}
    for entry in entries:
        if not isinstance(number := entry.get("task"), int):
            continue
        if entry.get("event") == "task.start":
            found.pop(number, None)
        found.setdefault(number, []).append(entry)
    return found


def overview(entries: Iterable[Entry], count: int = 15) -> str:
    found = answers(entries)
    if not found:
        return "Noch keine Antwort im Protokoll."
    lines = [f"{'Nr.':>6}  {'Zeit':<14}{'Dauer':>9}  Schritte  Ergebnis"]
    for number, parts in list(found.items())[-count:]:
        end = _last(parts, "task.end")
        faults = Counter[str](fault for part in parts if (fault := _fault(part)))
        state = STATES.get(str(end.get("state")), "?") if end else "läuft noch oder abgestürzt"
        told = ", ".join(f"{fault} ({n}×)" if n > 1 else fault for fault, n in faults.items())
        lines.append(
            f"{number:>6}  {_time(parts[0], '%d.%m. %H:%M'):<14}{_seconds(end.get('seconds')):>9}"
            f"  {end.get('steps', 0):>8}  {state}{f': {told}' if told else ''}"
        )
    return "\n".join(
        [
            *lines,
            "",
            "Einzelheiten: python cgd.py trace NUMMER, alle Fehler: python cgd.py trace --errors",
        ]
    )


def details(entries: Iterable[Entry], number: int) -> str:
    parts = answers(entries).get(number)
    if parts is None:
        return f"Zur Antwort {number} steht nichts mehr im Protokoll."
    start, end = _last(parts, "task.start"), _last(parts, "task.end")
    state = STATES.get(str(end.get("state")), "?") if end else "läuft noch oder abgestürzt"
    head = f"Antwort {number} vom {_time(parts[0], '%d.%m.%Y, %H:%M:%S')}: {state}"
    if end:
        head += f" nach {_seconds(end.get('seconds'))}"
        if waited := end.get("waited_s"):
            head += f", davon {_seconds(waited)} Warten auf deine Antwort"
    if tokens := start.get("context_tokens"):
        head += f"\nAnfang: {tokens} Tokens Verlauf in {start.get('messages')} Nachrichten"
    lines = [head, ""]
    rest = [e for e in parts if e.get("event") not in ("task.start", "task.end")]
    for position, entry in enumerate(rest):
        is_last = position == len(rest) - 1
        what, after = _line(entry)
        lines.append(
            f"{'└' if is_last else '├'}─ {what:<30}{_seconds(entry.get('seconds')):>9}  {after}"
        )
        bar = " " if is_last else "│"
        lines += [f"{bar}      {place}" for place in entry.get("at", ())]
    if failure := end.get("failure"):
        lines.append(f"\nGescheitert mit {failure}")
    return "\n".join(line.rstrip() for line in lines)


def errors(entries: Iterable[Entry]) -> str:
    """Grouped by kind, the most frequent first."""
    groups: dict[str, list[Entry]] = {}
    for entry in entries:
        if fault := _fault(entry):
            groups.setdefault(fault, []).append(entry)
    if not groups:
        return "Keine Fehler im Protokoll."
    lines: list[str] = []
    for fault, found in sorted(groups.items(), key=lambda g: -len(g[1])):
        last = found[-1]
        where = f", zuletzt bei Antwort {last['task']}" if last.get("task") else ""
        lines.append(f"{len(found):>4}×  {fault}, am {_time(last, '%d.%m. %H:%M')}{where}")
        lines += [f"         {place}" for place in last.get("at", ())[-3:]]
    return "\n".join(lines)


def _fault(entry: Entry) -> str:
    """What went wrong in an entry, or an empty text. A "no" of the user is no fault."""
    event = entry.get("event")
    if event == "tool":
        is_wrong = entry.get("state") in ("error", "interrupted")
        code = entry.get("code") or OUTCOMES.get(str(entry.get("state")), "")
        return f"{entry.get('tool')}: {code}" if is_wrong else ""
    if event == "model":
        outcome = str(entry.get("outcome"))
        return "" if outcome in ("stop", "stopped", "preempted") else f"Modell: {outcome}"
    if entry.get("level") in ("warning", "error", "critical"):
        text = entry.get("message") if event == "message" else event
        kind = entry.get("error") or entry.get("failure")
        return f"{text} {kind}" if kind else str(text)
    return ""


def _line(entry: Entry) -> tuple[str, str]:
    event, told = str(entry.get("event")), list[str]()
    outcome = str(entry.get("state") or entry.get("outcome") or entry.get("decision") or "")
    told.append(OUTCOMES.get(outcome, outcome))
    match event:
        case "model":
            name = f"Modell [{entry.get('profile')}]"
            if "prompt_tokens" in entry:
                speed = entry.get("tokens_per_second") or 0
                told.append(
                    f"{entry['prompt_tokens']} Tokens gelesen, {entry.get('output_tokens')} "
                    f"geschrieben ({speed:.0f}/s)"
                )
            slow = ((text, entry.get(key) or 0) for key, text in DETAILS.items())
            told += [f"{text} {_seconds(s)}" for text, s in slow if s >= SHORT]
        case "tool":
            name = f"Werkzeug {entry.get('tool')}"
            told += [str(entry.get("code") or ""), f"{entry.get('result_chars', 0)} Zeichen"]
        case "policy":
            name = f"Regel für {entry.get('tool')}"
            told += [f"Plugin {entry['plugin']} ist aus"] if entry.get("plugin") else []
        case "approval":
            name = "Deine Antwort"
        case "message":
            name, told = "Meldung", [str(entry.get("message")), str(entry.get("error") or "")]
        case _:
            name = event
            told.append(str(entry.get("error") or ""))
    return name, ", ".join(filter(None, told))


def _last(parts: Sequence[Entry], event: str) -> Entry:
    found = [part for part in parts if part.get("event") == event]
    return found[-1] if found else {}


def _time(entry: Entry, form: str) -> str:
    try:
        return datetime.fromisoformat(str(entry.get("time"))).strftime(form)
    except ValueError:
        return "?"


def _seconds(value: Any) -> str:
    if not isinstance(value, int | float):
        return ""
    return f"{value * 1000:.0f} ms" if value < 1 else f"{value:.1f} s".replace(".", ",")
