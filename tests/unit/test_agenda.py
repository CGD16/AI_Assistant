import asyncio
from pathlib import Path
from typing import Any

import pytest
from test_orchestrator import Client, request, run, store, turned_on, waiting_step, workspace
from test_reasoning import GOOD, as_json, ask, judged, read, says, step

from cgd import protocol as p
from cgd.domain.models import ChatRequest, Profile, StepState, TaskState
from cgd.domain.reflection import needs_plan
from cgd.llm.fake import FakeModel
from cgd.orchestrator import service
from cgd.orchestrator.agenda import (
    FAILURES_PER_GOAL,
    Agenda,
    Assessment,
    Change,
    Goal,
    is_same,
    outcome,
    written_files,
)
from cgd.orchestrator.service import Orchestrator
from cgd.storage.store import SqliteStore
from cgd.tools.fake_desktop import FakeDesktop

__all__ = ["store", "workspace"]  # fixtures

REPORT = "Projekt_Status_2027.md"
TASK = f"Such meinen Projektordner, lies alle READMEs und schreib den Stand in {REPORT}"
PLAN = {
    "goal": "Status schreiben", "assumptions": [], "tools": ["read_file", "write_file"],
    "goals": [
        {"what": "READMEs lesen", "done_when": "gelesen", "output": ""},
        {"what": "Bericht schreiben", "done_when": "Datei da", "output": REPORT},
    ],
    "stop_when": "nichts mehr offen",
}  # fmt: skip
WRITES = request("write_file", path=REPORT, content="# Status\nAlpha ist fertig.")


@pytest.fixture
def project(workspace: Path) -> Path:
    (workspace / "README.md").write_text("Alpha ist fertig.")
    return workspace


def last_told(model: FakeModel, number: int) -> str:
    return model.requests[number].messages[-1].content


# The whole loop


def test_a_task_runs_through_without_a_question(store: SqliteStore, project: Path):
    assert needs_plan(TASK)
    model = FakeModel(
        as_json(PLAN), request("list_directory", path="."), judged(next=1), read("README.md"),
        judged(1, next=2), WRITES, judged(2), says("Der Bericht ist fertig."), GOOD,
    )  # fmt: skip
    client, traces = ask(store, model, TASK)
    steps = [e.step for e in client.events if isinstance(e, p.StepChanged)]
    assert not any(s.state is StepState.WAITING for s in steps)
    assert (project / REPORT).read_text().startswith("# Status")
    assert "Jetzt dran: 2." in last_told(model, 5) and "[erledigt] READMEs" in last_told(model, 5)
    assert "Nichts ist mehr offen" in last_told(model, 7)
    assert store.turns(1)[0].answer == "Der Bericht ist fertig."
    assert ("Datei", f"{REPORT}: bestätigt") in traces[0].entries
    shown = [e.detail for e in client.events if isinstance(e, p.Thinking) and e.detail]
    assert shown[0] == "Teilziel 1 von 2: READMEs lesen"


def test_it_does_not_stop_in_the_middle(store: SqliteStore, project: Path):
    model = FakeModel(
        as_json(PLAN), read("README.md"), judged(1, next=2),
        says("Soll ich den Bericht schreiben?"),
        judged(next=2), WRITES, judged(2), says("Der Bericht ist fertig."), GOOD,
    )  # fmt: skip
    client, _ = ask(store, model, TASK)
    assert "Noch offen ist:\n- Bericht schreiben" in last_told(model, 5)
    assert "Soll ich" not in client.text() and (project / REPORT).exists()


def test_a_file_that_was_never_written_is_not_done(store: SqliteStore, project: Path):
    claims = says("Der Bericht ist fertig.")
    model = FakeModel(
        as_json(PLAN), read("README.md"), judged(1, 2), claims, judged(2),  # not accepted
        claims, judged(2), claims, judged(2), claims, judged(2),
    )  # fmt: skip
    ask(store, model, TASK)
    assert store.turns(1)[0].answer.endswith(f"Nicht geschrieben: {REPORT}.")


def test_a_file_that_cannot_be_read_back_is_not_done(
    store: SqliteStore, project: Path, monkeypatch: pytest.MonkeyPatch
):
    def differs(content: str | None, read: str) -> bool:
        return False

    monkeypatch.setattr(service, "is_same", differs)
    claims = says("Der Bericht ist fertig.")
    model = FakeModel(
        as_json(PLAN), read("README.md"), judged(1, next=2), WRITES, judged(2),
        *([claims, judged(2)] * 4),
    )  # fmt: skip
    _, traces = ask(store, model, TASK)
    assert ("Datei", f"{REPORT}: nicht bestätigt") in traces[0].entries
    assert f"Nicht bestätigt: {REPORT}." in store.turns(1)[0].answer


def test_the_same_failure_is_not_repeated(store: SqliteStore, project: Path):
    missing = read("GIBT_ES_NICHT.md")
    model = FakeModel(
        as_json(PLAN), missing, judged(next=1), missing, judged(next=1), missing, judged(next=1),
        says("Die Datei GIBT_ES_NICHT.md konnte ich nicht lesen, der Bericht fehlt noch."), GOOD,
    )  # fmt: skip
    ask(store, model, TASK)
    results = [s.result for s in store.turns(1)[0].steps]
    assert "RETRY_LIMIT" not in results[1] and "RETRY_LIMIT" in results[2]
    assert "list_directory" in results[2], "another way is named"
    told = [m.content for m in model.requests[3].messages if "Stand laut" in m.content][-1]
    assert "noch 2 Versuche" in told and "Andere Wege" in told
    # After the third failure, the budget of this goal is used up, and the next one follows.
    told = [m.content for m in model.requests[7].messages if "Stand laut" in m.content][-1]
    assert "[gescheitert] READMEs" in told and "Jetzt dran: 2." in told


def test_the_same_reading_is_not_repeated_without_a_change(store: SqliteStore, project: Path):
    one = read("README.md")
    model = FakeModel(one, one, one, WRITES, one, says("Alpha ist fertig."))
    ask(store, model, "Was steht da?")
    results = [s.result for s in store.turns(1)[0].steps]
    assert ["RETRY_LIMIT" in r for r in results] == [False, False, True, False, False]


def test_a_judgement_that_fails_does_not_stop_the_task(store: SqliteStore, project: Path):
    broken = says("kein JSON")
    model = FakeModel(
        as_json(PLAN), read("README.md"), broken, WRITES, judged(1, 2), says("Fertig."), GOOD
    )
    client, _ = ask(store, model, TASK)
    assert client.last(p.TaskFinished).state is TaskState.COMPLETED
    assert store.turns(1)[0].answer == "Fertig."


def test_old_results_make_room_and_leave_notes(
    store: SqliteStore, project: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(service, "CONDENSE_BELOW", 10**6)
    (project / "README.md").write_text("Alpha ist fertig. " * 60 + "ENDE")
    notes = as_json({"notes": ["README.md: Alpha fertig"]})
    model = FakeModel(
        as_json(PLAN), read("README.md"), judged(1, next=2), WRITES, judged(2), notes,
        says("Fertig."), GOOD,
    )  # fmt: skip
    ask(store, model, TASK)
    before, after = (
        "\n".join(m.content for m in model.requests[n].messages if m.role == "tool") for n in (3, 6)
    )
    assert "ENDE" in before and "ENDE" not in after and "gekürzt" in after
    assert "README.md: Alpha fertig" in last_told(model, 6)
    assert "ENDE" in store.turns(1)[0].steps[0].result, "only the model gets less"


# Interruptions


def both(store: SqliteStore, model: FakeModel, desktop: FakeDesktop, then: str) -> Client:
    client = Client()

    async def scenario(o: Orchestrator) -> None:
        o.attach(client, None)
        o.submit(client, TASK, Profile.CHAT)
        await client.finished()
        client.done.clear()
        desktop.user_is_active = False
        o.submit(client, then, Profile.CHAT)
        await client.finished()

    run(store, model, scenario, desktop)
    return client


def test_an_override_pauses_and_going_on_continues_with_the_open_goal(
    store: SqliteStore, project: Path, tmp_path: Path
):
    turned_on(tmp_path)
    desktop = FakeDesktop(["Hallo Welt"], "Rechner")
    desktop.user_is_active = True
    two = [*request("press_keys", keys="down")[:1], *WRITES]
    model = FakeModel(
        as_json(PLAN), read("README.md"), judged(1, next=2), two,
        says("Die READMEs sind gelesen, der Bericht ist noch offen."),
        WRITES, judged(2), says("Der Bericht ist fertig."), GOOD,
    )  # fmt: skip
    both(store, model, desktop, "Ja, weiter")
    first, second = store.turns(1)
    assert [s.state for s in first.steps] == [StepState.OK, StepState.INTERRUPTED]
    assert not model.requests[4].tools and "die Aufgabe ruht" in last_told(model, 4)
    # No new plan, and what is done stays done.
    assert model.requests[5].json_schema is None
    asked = next(m.content for m in reversed(model.requests[5].messages) if m.role == "user")
    assert "nächsten offenen Teilziel" in asked and TASK in asked
    assert "[erledigt] READMEs lesen" in last_told(model, 7)
    assert second.answer == "Der Bericht ist fertig." and (project / REPORT).exists()


def test_something_else_ends_an_open_task(store: SqliteStore, project: Path, tmp_path: Path):
    turned_on(tmp_path)
    desktop = FakeDesktop(["Hallo Welt"], "Rechner")
    desktop.user_is_active = True
    model = FakeModel(
        as_json(PLAN), request("press_keys", keys="down"), says("Pause."), says("Gern.")
    )
    both(store, model, desktop, "Danke dir")
    assert not any("Teilziel" in m.content for m in model.requests[3].messages)


def test_after_a_restart_going_on_plans_the_rest_anew(
    store: SqliteStore, project: Path, tmp_path: Path
):
    turned_on(tmp_path)
    desktop = FakeDesktop(["Hallo Welt"], "Rechner")
    desktop.user_is_active = True
    ask(store, FakeModel(as_json(PLAN), request("press_keys", keys="down"), says("Pause.")), TASK,
        desktop)  # fmt: skip
    model = FakeModel(as_json(PLAN), WRITES, judged(1, 2), says("Fertig."), GOOD)

    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, 1)
        o.submit(client, "weiter", Profile.CHAT)
        await client.finished()

    run(store, model, scenario)
    assert model.requests[0].json_schema and TASK in str(model.requests[0].messages)
    assert (project / REPORT).exists()


# The switch


def switched_on(store: SqliteStore, model: FakeModel, *questions: str) -> Client:
    """Only the first question has the switch on."""
    client = Client()

    async def scenario(o: Orchestrator) -> None:
        o.attach(client, None)
        for number, question in enumerate(questions):
            client.done.clear()
            o.submit(client, question, Profile.CHAT, agent=number == 0)
            await client.finished()

    run(store, model, scenario)
    return client


def test_the_switch_plans_one_request(store: SqliteStore, project: Path):
    question = f"Schreib {REPORT}"
    assert not needs_plan(question)
    model = FakeModel(
        as_json(PLAN), read("README.md"), judged(1, next=2), WRITES, judged(2), says("Fertig."),
        GOOD, says("Gern."),
    )  # fmt: skip
    client = switched_on(store, model, question, "Danke dir")
    assert any(isinstance(e, p.Thinking) and e.thinking == "planning" for e in client.events)
    assert [t.answer for t in store.turns(1)] == ["Fertig.", "Gern."]
    assert len(model.requests) == 8, "the second request is not planned"


def test_the_switch_works_without_a_usable_plan(store: SqliteStore, project: Path):
    model = FakeModel(says("kein JSON"), WRITES, judged(1), says("Fertig."), GOOD)
    client = switched_on(store, model, "Schreib den Bericht")
    shown = [e.detail for e in client.events if isinstance(e, p.Thinking) and e.detail]
    assert shown[0] == "Teilziel 1 von 1: Schreib den Bericht"


def test_the_switch_does_not_replace_an_approval(store: SqliteStore, project: Path):
    delete = request("delete_paths", paths=["README.md"])
    model = FakeModel(as_json(PLAN), delete, judged(), says("Nicht gelöscht."), judged(), GOOD)
    client = Client()

    async def scenario(o: Orchestrator) -> None:
        o.attach(client, None)
        o.submit(client, "Räum auf", Profile.CHAT, agent=True)
        step_id = await waiting_step(client)
        assert (project / "README.md").exists()
        o.decide(client, step_id, "deny")
        await client.finished()

    run(store, model, scenario)
    assert (project / "README.md").exists()


def test_going_on_keeps_the_switch_if_there_was_no_plan_yet(store: SqliteStore, project: Path):
    class Stopped(FakeModel):
        """The user stops the first request while it is planned."""

        orchestrator: Orchestrator | None = None

        async def stream(self, request: ChatRequest):
            if not self.requests:
                assert self.orchestrator
                self.orchestrator.cancel(1)
            async for event in super().stream(request):
                await asyncio.sleep(0)
                yield event

    model = Stopped(as_json(PLAN), as_json(PLAN), WRITES, judged(1, 2), says("Fertig."), GOOD)
    client = Client()

    async def scenario(o: Orchestrator) -> None:
        model.orchestrator = o
        o.attach(client, None)
        o.submit(client, "Schreib den Bericht", Profile.CHAT, agent=True)
        await client.finished()
        client.done.clear()
        o.submit(client, "weiter", Profile.CHAT)
        await client.finished()

    run(store, model, scenario)
    assert store.turns(1)[0].state is TaskState.CANCELLED
    assert model.requests[1].json_schema and store.turns(1)[1].answer == "Fertig."


# Bookkeeping


@pytest.mark.parametrize(
    ("tool", "result", "state", "expected"),
    [
        ("read_file", "Text", StepState.OK, "Erfolg"),
        ("read_file", "[Zeilen 1 bis 9 von 90. Weiter mit start_line=10.]", StepState.OK,
         "Teil-Erfolg"),
        ("search_files", "Keine offenen Treffer.", StepState.OK, "Teil-Erfolg"),
        ("run_code", "Traceback\nMit Fehler beendet (Code 1).", StepState.OK, "Fehler"),
        ("click", "", StepState.ERROR, "Fehler"),
        ("click", "", StepState.INTERRUPTED, "unterbrochen"),
        ("delete_paths", "", StepState.DENIED, "nicht erlaubt"),
    ],
)  # fmt: skip
def test_results_are_judged_by_what_happened(
    tool: str, result: str, state: StepState, expected: str
):
    assert outcome(step(tool, result, state)) == expected


def done(goal: int, next: int = 0) -> Assessment:
    change = Change(goal=goal, state="erledigt", why="")
    return Assessment(changes=[change], next=next, way="")


def test_only_a_success_can_finish_a_goal():
    agenda = Agenda("x", [Goal("a"), Goal("b")])
    agenda.record([step("read_file", "", StepState.ERROR)])
    agenda.apply(done(1, 2))
    assert agenda.goals[0].state == "offen"
    agenda.record([step("read_file", "Text")])
    agenda.apply(done(1, 2))
    assert agenda.goals[0].state == "erledigt" and agenda.current is agenda.goals[1]


def test_a_goal_can_still_succeed_later():
    agenda = Agenda("x", [Goal("a", state="teilweise"), Goal("b")])
    agenda.record([step("read_file", "Text")])
    agenda.apply(done(1, 2))
    assert agenda.goals[0].state == "erledigt"
    agenda.apply(Assessment(changes=[Change(goal=1, state="gescheitert", why="")], next=2, way=""))
    assert agenda.goals[0].state == "erledigt"


def test_a_goal_has_a_budget_which_going_on_renews():
    agenda = Agenda("x", [Goal("a"), Goal("b")])
    for _ in range(FAILURES_PER_GOAL - 1):
        agenda.record([step("click", "", StepState.ERROR)])
        agenda.apply(None)
    assert "Datei-Werkzeuge" in agenda.status() and agenda.position == 0
    agenda.resume()
    assert agenda.goals[0].failures == 0
    for _ in range(FAILURES_PER_GOAL):
        agenda.record([step("click", "", StepState.ERROR)])
        agenda.apply(None)
    assert agenda.goals[0].state == "gescheitert" and agenda.position == 1


def test_another_name_is_fine_unless_the_user_has_given_one():
    given: dict[str, Any] = {"files": {"stand.md": True}}
    assert not Agenda("Schreib einen Bericht", [Goal("a", output="b.md")], **given).findings("ok.")[
        1:
    ]
    named = Agenda("Schreib b.md", [Goal("a", output="b.md", state="erledigt")], **given)
    assert named.findings("ok.")[0].notice == "Nicht geschrieben: b.md."


def test_written_files_are_compared():
    steps = [
        step("write_file", "ok", path="a/b.md", content="# Titel\nText"),
        step("copy_file", "ok", source="x.md", target="y.md"),
        step("write_file", "", StepState.ERROR, path="c.md", content="x"),
    ]
    assert written_files(steps) == {"a/b.md": "# Titel\nText", "y.md": None}
    assert is_same("# Titel\nText", "[Zeilen 1 bis 2 von 2.]\n# Titel\nText")
    assert is_same("# Titel\n**Text**", "Titel\nText")
    assert not is_same("# Titel\nText", "[Zeilen 1 bis 1 von 1.]\nAlt")
    assert not is_same("Text", "[Zeilen 1 bis 0 von 0.]\n")
