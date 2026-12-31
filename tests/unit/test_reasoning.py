import asyncio
import json
from collections.abc import AsyncGenerator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from test_orchestrator import Client, click_on, request, run, store, turned_on, workspace

from cgd import protocol as p
from cgd.domain.models import (
    ChatRequest,
    Finished,
    ModelEvent,
    Origin,
    Profile,
    Step,
    StepState,
    TaskState,
    TextDelta,
    ToolCall,
)
from cgd.domain.reflection import admits_a_gap, needs_plan
from cgd.llm.fake import FakeModel
from cgd.orchestrator import service
from cgd.orchestrator.reasoning import Checker, Trace, correction, read_review, releasable
from cgd.orchestrator.service import Orchestrator
from cgd.storage.store import SqliteStore
from cgd.tools.fake_desktop import FakeDesktop

__all__ = ["store", "workspace"]  # fixtures

END = Finished("stop", 10, 5, 50.0)
TODAY = date(2026, 12, 30)
PLAN = {
    "goal": "Summe", "assumptions": ["zwei Dateien"], "goals": [
        {"what": "beide lesen", "done_when": "Beträge bekannt", "output": ""},
        {"what": "rechnen", "done_when": "Summe da", "output": ""},
    ],
    "tools": ["read_file", "run_code", "gibt_es_nicht"], "stop_when": "beide gelesen",
}  # fmt: skip
LARGE = "Vergleiche alle Rechnungen im Ordner und nenne die Summe"


def says(text: str) -> list[ModelEvent]:
    return [TextDelta(text), END]


def as_json(value: Any) -> list[ModelEvent]:
    return says(json.dumps(value))


def judged(*done: int, next: int = 0) -> list[ModelEvent]:
    changes = [{"goal": n, "state": "erledigt", "why": ""} for n in done]
    return as_json({"changes": changes, "next": next, "way": "weiter"})


GOOD = as_json({"parts": [{"what": "Summe", "state": "belegt"}], "problems": []})


def ask(
    store: SqliteStore, model: Any, question: str, desktop: FakeDesktop | None = None
) -> tuple[Client, list[Trace]]:
    client, traces = Client(), list[Trace]()

    async def scenario(o: Orchestrator) -> None:
        o.attach(client, None)
        o.submit(client, question, Profile.CHAT)
        await client.finished()
        traces.extend(o.traces())

    run(store, model, scenario, desktop)
    return client, traces


# Which requests are planned


@pytest.mark.parametrize(
    "question",
    [
        LARGE,
        "Fass alle PDFs im Ordner FAU zusammen",
        "Erstelle eine Auswertung meiner Kontoauszüge",
        "Was kosten alle Rechnungen insgesamt?",
        "Öffne zuerst den Kalender, lies die Termine und schreib sie dann in eine Datei",
        "Vergleiche sie\n[Anhang: a.pdf]\n[Anhang: b.pdf]",
        "1. Lies a\n2. Lies b\n3. Schreib c",
        "Erstelle ein Skript, teste es und verbessere es, bis alles läuft",
        "Lies den Code im Ordner Wetterstation, finde den Fehler, behebe ihn und teste es",
        "Arbeite agentisch: schreib ein Skript",
        "Nutze den Agenten-Modus und schreib ein Skript",
        "Arbeite das Schritt für Schritt ab",
        "Mach dir zuerst einen Plan und schreib dann ein Skript",
    ],
)
def test_larger_tasks_are_planned(question: str):
    assert needs_plan(question)


@pytest.mark.parametrize(
    "question",
    [
        "Scroll runter", "Öffne einen neuen Tab", "Öffne den Bericht", "Was ist 17 mal 23?",
        "Öffne den Taschenrechner und rechne 3 + 5", "Lies die Mail von Anna vor",
        "Was ist der Unterschied zwischen TCP und UDP?", "Welche Termine habe ich heute?",
        "Öffne Firefox und dann YouTube", "ja, mach weiter", "Fass die Mail zusammen",
        "Lösche alle Dateien im Ordner Test", "Schreib eine Geschichte über drei Drachen",
        "Was ist agentic coding?", "Arbeite nicht agentisch", "Mach einen Plan für meinen Urlaub",
        "Erklär mir Schritt für Schritt, wie Brot entsteht", "Schreib ein Skript und teste es",
    ],
)  # fmt: skip
def test_everyday_requests_lose_no_time(question: str):
    assert not needs_plan(question)


def test_an_everyday_request_calls_the_model_once(store: SqliteStore):
    model = FakeModel(says("Gern."))
    _, traces = ask(store, model, "Danke dir")
    assert len(model.requests) == 1 and not traces


# Plan


@pytest.fixture
def bills(workspace: Path) -> Path:
    (workspace / "Rechnung A.txt").write_text("Betrag: 100,50 €")
    (workspace / "Rechnung B.txt").write_text("Betrag: 20,00 €")
    return workspace


def read(name: str) -> list[ModelEvent]:
    return request("read_file", path=name)


def test_a_plan_stays_internal_and_keeps_the_beginning_of_the_prompt(
    store: SqliteStore, bills: Path
):
    model = FakeModel(
        as_json(PLAN), read("Rechnung A.txt"), judged(next=1), read("Rechnung B.txt"),
        judged(1, next=2), request("run_code", language="python", code="print(100.5 + 20)"),
        judged(2), says("Zusammen sind es 120,50 €."), GOOD,
    )  # fmt: skip
    client, traces = ask(store, model, LARGE)
    planning, first = model.requests[:2]
    assert planning.json_schema and planning.tools == first.tools
    assert planning.messages[0] == first.messages[0], "otherwise the cache would be lost"
    assert "Interner Plan" in first.messages[1].content
    assert "gibt_es_nicht" not in first.messages[1].content
    answer = store.turns(1)[0].answer
    assert answer == "Zusammen sind es 120,50 €."
    assert "Plan" not in client.text() and client.last(p.TaskFinished).notice is None
    states = [e.thinking for e in client.events if isinstance(e, p.Thinking)]
    assert states[0] == "planning" and states[-1] == "checking" and "working" in states
    kinds = list(dict.fromkeys(kind for kind, _ in traces[0].entries))
    assert kinds == ["Plan", "Schritt", "Bewertung", "Gegenlesen", "Ergebnis"]


@pytest.mark.parametrize("bad", ["kein JSON", '{"goal": 3}', ""])
def test_without_a_usable_plan_the_task_begins_anyway(store: SqliteStore, bad: str):
    model = FakeModel([TextDelta(bad), END], says("Es gibt keine Rechnungen."))
    client, traces = ask(store, model, LARGE)
    assert client.last(p.TaskFinished).state is TaskState.COMPLETED
    assert "Kein brauchbarer Plan" in traces[0].entries[0][1]


def test_a_plan_that_takes_too_long_is_given_up(
    store: SqliteStore, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(service, "PLAN_SECONDS", 0.05)

    class Slow:
        calls = 0

        async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(60)
            yield TextDelta("Fertig.")
            yield END

    client, _ = ask(store, Slow(), LARGE)
    assert client.last(p.TaskFinished).state is TaskState.COMPLETED


# Checking before the answer is shown


def test_a_guessed_sum_never_reaches_the_user(store: SqliteStore, bills: Path):
    model = FakeModel(
        read("Rechnung A.txt"),
        [TextDelta(t) for t in ("Hier ist das Ergebnis. ", "Es sind ", "130", ",50 €. ", "Ja.")]
        + [END],
        read("Rechnung B.txt"),
        says("Es sind 100,50 € und 20,00 €."),
    )
    client, traces = ask(store, model, "Was kostet Rechnung A und B?")
    shown = "".join(e.text for e in client.events if isinstance(e, p.TextAdded))
    assert "130,50" not in shown and shown.startswith("Hier ist das Ergebnis.")
    told = model.requests[2].messages[-1].content
    assert "130,50 €" in told and "run_code" in told and "Hier ist das Ergebnis." in told
    assert client.last(p.TaskFinished).notice is None
    assert "130,50 €" in traces[0].entries[0][1]


def test_what_stays_unproven_is_named(store: SqliteStore, bills: Path):
    wrong = says("Es sind 130,50 €.")
    model = FakeModel(read("Rechnung A.txt"), wrong, wrong)
    client, traces = ask(store, model, "Was kostet das?")
    # Part of the answer, because whoever only listens has to know it as well.
    assert store.turns(1)[0].answer == "Es sind 130,50 €.\n\nNicht belegt: 130,50 €."
    assert client.text().endswith("Nicht belegt: 130,50 €.")
    assert len(model.requests) == 3, "one more attempt, not a loop"
    assert traces[0].entries[-1] == ("Offen", "Nicht belegt: 130,50 €.")


def test_a_wrong_calculation_is_corrected_without_any_tool(store: SqliteStore):
    model = FakeModel(says("Das macht 12 + 13 = 26."), says("Das macht 12 + 13 = 25."))
    client, _ = ask(store, model, "Rechne das zusammen")
    assert client.text() == "Das macht 12 + 13 = 25."


def test_a_mistake_of_the_user_may_be_repeated(store: SqliteStore):
    model = FakeModel(says("Nein, 3 + 5 = 9 ist falsch."))
    client, _ = ask(store, model, "Stimmt 3 + 5 = 9?")
    assert client.last(p.TaskFinished).notice is None


def test_the_review_sends_a_draft_back_once(store: SqliteStore, bills: Path):
    found = {
        "parts": [{"what": "Gas", "state": "fehlt"}],
        "problems": [{"problem": "Rechnung B fehlt", "fix": "lesen"}],
    }
    model = FakeModel(
        as_json(PLAN), read("Rechnung A.txt"), judged(1, 2), says("Es ist nur eine."),
        as_json(found), read("Rechnung B.txt"), judged(), says("Es sind zwei."),
    )  # fmt: skip
    client, _ = ask(store, model, LARGE)
    told = model.requests[5].messages[-1].content
    assert "Rechnung B fehlt (lesen)" in told and "Zu „Gas“" in told
    draft, note = model.requests[7].messages[-2:]
    assert draft.content == "Es ist nur eine." and "nichts gesehen" in note.content
    shown = "".join(e.text for e in client.events if isinstance(e, p.TextAdded))
    assert shown == "Es sind zwei." and len(model.requests) == 8


def test_a_misread_entry_does_not_get_into_the_answer(store: SqliteStore, tmp_path: Path):
    turned_on(tmp_path)
    desktop = FakeDesktop(["Rechnung von Post factum     20:45"], "Rechner", "Posteingang")

    def opens(events: list[list[Any]]) -> None:
        if ["button", 0x110, 1] in events:
            desktop.texts = ["Dein Paket kommt heute", "Hallo und guten Morgen"]

    desktop.on_play = opens
    model = FakeModel(
        request("look_at_screen"), click_on("Rechnung von Post factum     20:45", 1),
        says("Die Rechnung kommt von Post factum."),
        says("Ob das die Rechnung ist, ist nicht sicher: Offen ist eine Paketnachricht."),
    )  # fmt: skip
    client, _ = ask(store, model, "Fass die Rechnung zusammen", desktop)
    assert "UNCONFIRMED" in model.requests[2].messages[-1].content
    assert "zählt nicht als erledigt" in model.requests[3].messages[-1].content
    assert "kommt von Post" not in client.text()


def test_a_held_draft_is_not_shown_after_a_stop(store: SqliteStore):
    class Stuck:
        calls = 0

        async def stream(self, request: ChatRequest) -> AsyncGenerator[ModelEvent]:
            self.calls += 1
            if self.calls == 1:
                yield TextDelta(json.dumps(PLAN))
                yield END
                return
            yield TextDelta("Ungeprüft: 5 €")
            await asyncio.sleep(60)

    client = Client()

    async def scenario(o: Orchestrator) -> None:
        o.attach(client, None)
        o.submit(client, LARGE, Profile.CHAT)
        await asyncio.sleep(0.05)
        o.cancel(1)
        assert (await client.finished()).state is TaskState.CANCELLED

    run(store, Stuck(), scenario)
    assert store.turns(1)[0].answer == ""


def test_deleting_a_conversation_deletes_its_trace(store: SqliteStore):
    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, None)
        o.submit(client, LARGE, Profile.CHAT)
        await client.finished()
        assert len(o.traces()) == 1
        o.delete(1)
        assert not o.traces()

    run(store, FakeModel(as_json(PLAN), says("Keine da.")), scenario)


# What has to be looked at


def step(tool: str, result: str, state: StepState = StepState.OK, **arguments: Any) -> Step:
    call = ToolCall(tool, arguments)
    return Step(1, 0, "", call, f"{tool}: x", state=state, result=result, origin=Origin.PRIVATE)


def found(question: str, answer: str, *steps: Step, is_large: bool = True) -> str:
    checker = Checker(question, (), steps, TODAY, is_large=is_large)
    return " ".join(finding.notice for finding in checker.findings(answer))


LIST = step("list_directory", "a.pdf  (1 KB, geändert 2026-12-30 10:00)\nb.pdf  (2 KB)\nc.txt")
READ_A = step("read_file", "Text", path="x/a.pdf")


def test_files_that_were_only_listed_are_named():
    question = "Fass alle PDFs zusammen"
    assert found(question, "Fertig.", LIST, READ_A) == "Nicht gelesen: b.pdf."
    assert not found(question, "Fertig.", LIST, READ_A, step("read_file", "T", path="b.pdf"))
    assert not found(question, "b.pdf konnte ich nicht öffnen.", LIST, READ_A)
    assert not found("Fass die erste PDF zusammen", "Fertig.", LIST, READ_A)


def test_attachments_have_to_be_looked_at():
    question = "Was ist das?\n[Anhang: Anhänge/foto.jpg]"
    assert "foto.jpg" in found(question, "Ein Hund.", is_large=False)
    seen = step("read_file", "[Bild]", path="Anhänge/foto.jpg")
    assert not found(question, "Ein Hund.", seen, is_large=False)


def test_a_part_is_not_the_whole():
    part = step("read_file", "[Zeilen 1 bis 9 von 90. Weiter mit start_line=10.]\nx", path="a.txt")
    rest = step("read_file", "[Zeilen 10 bis 90 von 90.]\nx", path="a.txt", start_line=10)
    assert "zum Teil gelesen" in found("Fass a.txt zusammen", "Fertig.", part, is_large=False)
    assert not found("Fass a.txt zusammen", "Fertig.", part, rest, is_large=False)
    assert not found("Lies die erste Seite vor", "Fertig.", part, is_large=False)


def test_a_gap_that_is_named_is_no_problem():
    text = json.dumps({"parts": [{"what": "Gasrechnung", "state": "fehlt"}], "problems": []})
    assert read_review(text, "Strom kostet 5 €. Eine Gasrechnung habe ich nicht gefunden.") == []
    assert read_review(text, "Es gibt keine Gasrechnung im Ordner.") == []
    assert read_review(text, "Strom kostet 5 €.")
    assert read_review("kein JSON", "") is None


def test_numbers_in_a_report_are_checked_as_well():
    bill = step("read_file", "Betrag: 100,50 €", path="a.pdf")
    report = step("write_file", "ok", path="x/bericht.md", content="Summe: 130,50 €")
    fixed = step("edit_file", "ok", path="x/bericht.md", old_text="130,50", new_text="100,50")
    program = step("write_file", "ok", path="x/a.py", content="# 7,77 €")
    wrong = found("Schreib einen Bericht", "Fertig.", bill, report)
    assert wrong == "In bericht.md: Nicht belegt: 130,50 €."
    assert not found("Schreib einen Bericht", "Fertig.", bill, report, fixed, program)


def test_a_failed_step_is_not_done():
    failed = step("click", "ohne Wirkung", StepState.ERROR)
    assert "Nicht bestätigt" in found("Öffne die Mail", "Die Mail ist offen.", failed)
    assert not found("Öffne die Mail", "Das hat leider nicht geklappt.", failed)
    refused = step("delete_paths", "", StepState.DENIED)
    assert not found("Lösch das", "In Ordnung, alles bleibt.", refused)


@pytest.mark.parametrize(
    "text", ["Seite 3 fehlt.", "Das ist unsicher.", "Ich konnte B nicht lesen"]
)
def test_gaps_that_are_admitted(text: str):
    assert admits_a_gap(text)
    assert not admits_a_gap("Beide Rechnungen sind bezahlt.")


def test_text_flows_until_there_is_a_number():
    assert releasable("Das sind ungefähr") == len("Das sind ungefähr")
    assert releasable("Es sind 5") == 0
    assert releasable("Am 3. Mai") == 0, "this is no end of a sentence"
    assert releasable("Es sind 5 €. Und 6") == len("Es sind 5 €. ")


def test_the_correction_goes_on_after_what_was_heard():
    assert "ganze Antwort neu" in correction(["x"], "")
    assert "Es sind zwei." in correction(["x"], "Es sind zwei.")
