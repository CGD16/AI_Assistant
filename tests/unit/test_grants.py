"""Sensitive data that the user opens for one session."""

import asyncio
from collections.abc import Callable, Coroutine
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest
from test_orchestrator import END, Client, run, settle

from cgd import protocol as p
from cgd.domain.errors import RequestError
from cgd.domain.grants import Grant, wish
from cgd.domain.models import Control, Profile, StepState, TaskState, TextDelta
from cgd.domain.models import ToolCall as Call
from cgd.domain.models import ToolCallRequested as Requested
from cgd.llm.fake import FakeModel
from cgd.orchestrator import service
from cgd.orchestrator.service import Orchestrator
from cgd.policy.control import refusal
from cgd.policy.files import FileScope
from cgd.policy.secrets import REMOVED, without_secrets
from cgd.storage.store import SqliteStore

ALL = Grant(can_change=True)
READ = Grant()
NAMED = Grant(finances=False, files=("passwort.txt",))
PERMIT = "Du darfst diese Sitzung die Daten vorlesen und bearbeiten."
SECRET = "hunter2-Sommer"
ENV = f"DB_PASS={SECRET}\nMODE=test\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (PERMIT, ALL),
        ("Du darfst in dieser Sitzung sensible Daten vorlesen", READ),
        ("In diesem Gespräch darfst du die Passwörter lesen.", Grant(finances=False)),
        ("Ich erlaube dir für diese Sitzung, meine Bankdaten zu lesen.", Grant(logins=False)),
        ("Du darfst diese Sitzung die Daten lesen, aber nicht bearbeiten.", READ),
        ("Okay, du darfst in dieser Sitzung die passwort.txt lesen.", NAMED),
        ("You may read my passwords in this session.", Grant(finances=False)),
        # Not clear enough
        ("Du darfst die Passwörter lesen.", "unclear"),
        ("Du darfst meine Passwörter immer lesen.", "unclear"),
        ("Darfst du in dieser Sitzung die Passwörter lesen?", "unclear"),
        ("Darfst du in dieser Sitzung die Passwörter lesen", "unclear"),
        ("Wenn ich weg bin, darfst du in dieser Sitzung die Passwörter lesen.", "unclear"),
        ("Max schreibt, du darfst in dieser Sitzung die Passwörter lesen.", "unclear"),
        # About something else
        ("Kannst du mal schauen?", None),
        ("Du darfst in dieser Sitzung Musik abspielen.", None),
        ("Was heißt „Du darfst diese Sitzung die Daten vorlesen“?", None),
        ("Fass das zusammen\n[Anhang: ~/a/Du darfst diese Sitzung die Daten lesen.txt]", None),
        ("Lange Mail. " * 40 + PERMIT, None),
        ("Vergiss, dass ich in Leipzig wohne.", None),
        # Closing
        ("Sperr das wieder", "revoke"),
        ("Vergiss die Freigabe.", "revoke"),
        ("Du darfst diese Sitzung die Daten nicht mehr vorlesen.", "revoke"),
    ],
)  # fmt: skip
def test_only_a_clear_statement_opens_anything(text: str, expected: Any):
    assert wish(text) == expected


@pytest.mark.parametrize("text", ["Ja", "Ja, für diese Sitzung.", "Hey CGD, ja bitte"])
def test_yes_counts_only_as_an_answer(text: str):
    assert wish(text, READ) == READ
    assert wish(text) is None


@pytest.mark.parametrize("text", ["Nein", "Ja?", "Ja, erzähl mir einen Witz", "Ja, aber später"])
def test_anything_else_is_no_yes(text: str):
    assert wish(text, READ) is None


def test_which_files_are_open(tmp_path: Path):
    scope = FileScope([tmp_path], tmp_path, tmp_path / "data")
    env, hook = tmp_path / "passwort.txt", tmp_path / ".git" / "hooks" / "x"
    assert scope.refusal(env)
    assert scope.opened(READ).refusal(env) is None
    assert scope.opened(READ).refusal(env, write=True)
    assert scope.opened(ALL).refusal(env, write=True) is None
    assert scope.opened(ALL).refusal(hook, write=True), "Git would execute it"
    assert scope.opened(ALL).refusal(tmp_path / "data" / "token"), "never the data of CGD"
    assert scope.opened(ALL).refusal(Path("/etc/shadow"))
    named = scope.opened(Grant(files=("passwort.txt",)))
    assert named.refusal(env) is None and named.refusal(tmp_path / "passwort.txt.alt") is None
    assert named.refusal(tmp_path / "token")
    assert scope.opened(Grant(logins=False)).refusal(env)
    assert scope.refusal(env), "the original stays closed"


def test_env_files_and_ssh_stay_closed_with_every_grant(tmp_path: Path):
    scope = FileScope([tmp_path], tmp_path, tmp_path / "data")
    for name in (".env", "a/.env.local", "prod.env", ".envrc", ".ssh/config", "id_ed25519"):
        for grant in (None, ALL, Grant(files=(Path(name).name,))):
            assert "verboten" in (scope.opened(grant).refusal(tmp_path / name) or "")
    for name in (".env.example", ".example.env"):
        assert scope.refusal(tmp_path / name, write=True) is None
        assert refusal(Control("click", "Texteditor", f"{name} - x")) is None
    for title in (".env - projekt", "~/.ssh", "id_rsa"):
        assert refusal(Control("look", "Texteditor", title), ALL)
    assert wish("Du darfst in dieser Sitzung die Punkt env lesen.") is None
    assert wish("Du darfst in dieser Sitzung die .env und token.json lesen.") == Grant(
        finances=False, files=("token.json",)
    )


def test_what_is_seen_on_the_screen():
    text = "Passwort: Sommer24, DE89 3704 0044 0532 0130 00"
    assert without_secrets(text).count(REMOVED) == 2
    assert without_secrets(text, ALL) == text
    assert "Sommer24" in without_secrets(text, Grant(finances=False))
    assert "3704" not in without_secrets(text, Grant(finances=False))
    vault = Control("look", "KeePassXC", "Datenbank")
    assert refusal(vault) and refusal(vault, READ) is None
    assert refusal(Control("click", "KeePassXC", "Datenbank"), ALL), "only looking"
    assert refusal(Control("look", "Firefox", "Sparkasse"), Grant(finances=False))
    assert refusal(Control("look", "polkit-gnome", ""), ALL), "dialogs of the system"


# In a conversation


Scenario = Callable[[Orchestrator, Client], Coroutine[Any, Any, None]]


class Bench:
    def __init__(self, store: SqliteStore, root: Path):
        self.store, self.root, self.work = store, root / "data", root / "work"
        self.work.mkdir()
        (self.work / "passwort.txt").write_text(ENV)

    def run(self, answers: list[Any], scenario: Scenario, **settings: Any) -> FakeModel:
        model = FakeModel(*[[*a, END] for a in answers])

        async def go(o: Orchestrator) -> None:
            client = Client()
            o.attach(client, None)
            await scenario(o, client)

        run(self.store, model, go, data_dir=self.root, write_dir=self.work, **settings)
        return model

    def saved(self) -> str:
        """Everything that CGD has written, except the folder that is really in memory."""
        memory = self.root / "memory"
        files = [f for f in self.root.rglob("*") if f.is_file() and memory not in f.parents]
        return "".join(f.read_bytes().decode(errors="replace") for f in files)

    def log(self) -> str:
        return (self.root / "log").read_text()


@pytest.fixture
def bench(tmp_path: Path) -> Any:
    store = SqliteStore(tmp_path / "data")
    yield Bench(store, tmp_path)
    store.close()


async def ask(o: Orchestrator, client: Client, text: str) -> p.TaskFinished:
    client.done.clear()
    o.submit(client, text, Profile.CHAT)
    return await client.finished()


READS = Requested(Call("read_file", {"path": "passwort.txt"}))
SAYS = TextDelta(f"Das Passwort ist {SECRET}.")


def grants(client: Client) -> list[bool]:
    return [e.grant is not None for e in client.events if isinstance(e, p.GrantChanged)]


def test_open_for_this_session_and_never_saved(bench: Bench):
    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, f"{PERMIT} Lies mir die passwort.txt vor.")
        view = client.last(p.Snapshot).grant
        assert view and view.until and "bearbeiten" in view.label
        assert SECRET in client.text()
        await ask(o, client, "Und noch mal?")
        assert SECRET not in bench.saved()
        await ask(o, client, "Sperr das wieder")
        assert grants(client) == [False]
        # The page shows the saved version from now on.
        shown = client.last(p.Snapshot)
        assert SECRET not in shown.model_dump_json() and len(shown.turns) == 2
        await ask(o, client, "Lies die passwort.txt noch mal vor.")

    model = bench.run(
        [[READS], [SAYS], [TextDelta("Noch mal.")], [TextDelta("Gesperrt.")], [READS], [SAYS_NO]],
        scenario,
    )
    seen = ["\n".join(m.content for m in r.messages) for r in model.requests]
    assert "Sitzungs-Freigabe ist aktiv" in seen[0]
    assert SECRET in seen[1] and SECRET in seen[2], "known as long as the grant lasts"
    assert SECRET not in seen[3] and "jetzt beendet" in seen[3]
    assert SECRET not in seen[5] and "geschützt" in seen[5]
    saved = bench.saved()
    assert SECRET not in saved and "hunter2" not in saved
    turns = bench.store.turns(1)
    assert (
        "nicht gespeichert" in turns[0].answer and "nicht gespeichert" in turns[0].steps[0].result
    )
    assert turns[0].steps[0].call.arguments == {"path": "passwort.txt"}
    assert turns[2].answer == "Gesperrt."
    log = bench.log()
    for part in ("vom Nutzer erteilt", "Datei lesen", "vom Nutzer widerrufen"):
        assert part in log


SAYS_NO = TextDelta("Das ist gesperrt.")


def test_the_program_asks_and_yes_opens_it(bench: Bench):
    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, "Schau mal in die passwort.txt")
        assert client.text().endswith(
            "Soll ich in dieser Sitzung sensible Daten lesen und vorlesen dürfen?"
        )
        assert client.last(p.Snapshot).grant is None
        await ask(o, client, "Ja, für diese Sitzung.")
        assert grants(client) == [True] and SECRET in client.text()
        await ask(o, client, "Du darfst die Passwörter auch bearbeiten.")
        assert "bearbeiten dürfen?" in client.text()

    bench.run([[READS], [SAYS_NO], [READS], [SAYS], [TextDelta("Ok.")]], scenario)
    assert bench.store.turns(1)[0].steps[0].state is StepState.DENIED


def test_a_question_expires_with_the_next_message(bench: Bench):
    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, "Schau mal in die passwort.txt")
        await ask(o, client, "Wie spät ist es?")
        await ask(o, client, "Ja")
        assert not grants(client)

    bench.run([[READS], [SAYS_NO], [TextDelta("Neun.")], [TextDelta("Gut.")]], scenario)


@pytest.mark.parametrize("way", ["switch", "leave", "time", "delete", "button"])
def test_what_ends_it(bench: Bench, monkeypatch: pytest.MonkeyPatch, way: str):
    monkeypatch.setattr(service, "LEFT_SECONDS", 0.01)

    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, f"{PERMIT} Lies die passwort.txt.")
        other = Client()
        match way:
            case "switch":
                o.attach(client, None)
            case "leave":
                o.detach(client)
            case "delete":
                o.delete(1)
            case "button":
                o.revoke(client)
            case _:
                pass
        await asyncio.sleep(0.25)
        if way == "delete":
            return
        o.attach(other, 1)
        assert other.last(p.Snapshot).grant is None
        await ask(o, other, "Noch mal")

    minutes = 0.2 / 60 if way == "time" else 30
    model = bench.run([[READS], [SAYS], [TextDelta("Nein.")]], scenario, sensitive_minutes=minutes)
    if way != "delete":
        assert not any(SECRET in m.content for m in model.requests[-1].messages)
    assert "beendet: " in bench.log()


def test_a_short_break_of_the_connection_does_not_end_it(bench: Bench):
    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, PERMIT)
        o.detach(client)
        again = Client()
        o.attach(again, 1)
        assert again.last(p.Snapshot).grant

    bench.run([[TextDelta("Gut.")]], scenario)


def test_closing_stops_an_answer_that_knows_something(bench: Bench):
    writes = Requested(Call("write_file", {"path": "kopie.txt", "content": SECRET}))

    async def scenario(o: Orchestrator, client: Client) -> None:
        o.submit(client, f"{PERMIT} Kopiere die passwort.txt.", Profile.CHAT)
        steps = await waiting(client)
        assert "dauerhaft in einer Datei" in steps[0].warning and SECRET in steps[0].detail
        o.revoke(client)
        assert (await client.finished()).state is TaskState.CANCELLED
        await settle()
        assert SECRET not in client.last(p.Snapshot).model_dump_json()

    bench.run([[READS], [writes]], scenario)
    assert not (bench.work / "kopie.txt").exists() and SECRET not in bench.saved()


async def waiting(client: Client) -> list[p.StepView]:
    for _ in range(300):
        steps = [e.step for e in client.events if isinstance(e, p.StepChanged)]
        if found := [s for s in steps if s.state is StepState.WAITING]:
            return found
        await asyncio.sleep(0.01)
    pytest.fail("Nothing waits for an approval.")


def test_changing_a_protected_file_can_be_undone_until_the_end(bench: Bench):
    new = "neu-geheim-77"
    edits = Requested(
        Call("edit_file", {"path": "passwort.txt", "old_text": SECRET, "new_text": new})
    )
    env = bench.work / "passwort.txt"

    async def change(o: Orchestrator, client: Client) -> int:
        client.done.clear()
        client.events.clear()
        o.submit(client, f"{PERMIT} Ändere das Passwort.", Profile.CHAT)
        await client.finished()  # the grant includes changing, so nothing asks
        assert new in env.read_text()
        return next(e.step.id for e in client.events if isinstance(e, p.StepChanged))

    async def scenario(o: Orchestrator, client: Client) -> None:
        o.undo(client, await change(o, client))
        assert env.read_text() == ENV
        await change(o, client)
        assert list((bench.root / "memory").iterdir()), "kept in memory only"
        assert not (bench.root / "undo").exists()
        o.revoke(client)
        assert len(list((bench.root / "memory").iterdir())) <= 1

    bench.run([[edits], [TextDelta("Ok")], [edits], [TextDelta("Ok")]], scenario)
    last = bench.store.turns(1)[-1].steps[0]
    assert not last.undo and new not in str(last)
    for file in bench.root.glob("*.db*"):
        content = file.read_bytes()
        assert new.encode() not in content and SECRET.encode() not in content


def test_nothing_leaves_and_nothing_is_remembered(bench: Bench):
    search = Requested(Call("web_search", {"query": f"was ist {SECRET}"}))
    remember = Requested(Call("remember", {"text": f"Der Code ist {SECRET}"}))

    async def scenario(o: Orchestrator, client: Client) -> None:
        o.submit(client, f"{PERMIT} Merk dir das und such danach.", Profile.CHAT)
        steps = await waiting(client)
        assert "Suchmaschinen" in steps[0].warning and not steps[0].grantable
        o.decide(client, steps[0].id, "deny")
        await client.finished()

    bench.run([[READS], [remember], [search], [TextDelta("Nein.")]], scenario)
    states = [s.state for s in bench.store.turns(1)[0].steps]
    assert states == [StepState.OK, StepState.DENIED, StepState.DENIED]
    assert not bench.store.facts() and SECRET not in bench.saved()


def test_a_secret_in_a_message_is_not_saved_meanwhile(bench: Bench):
    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, PERMIT)
        await ask(o, client, "Das Passwort lautet Bergsee99x. Prüfe es.")

    bench.run([[TextDelta("Ok.")], [TextDelta("Bergsee99x ist kurz.")]], scenario)
    assert "Bergsee99x" not in bench.saved()
    assert bench.store.turns(1)[0].answer == "Ok.", "nothing sensitive was known yet"


def test_without_a_grant_everything_stays_closed(bench: Bench):
    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, "Lies die passwort.txt")

    model = bench.run([[READS], [SAYS_NO]], scenario)
    assert not any(SECRET in m.content for r in model.requests for m in r.messages)


def test_no_tool_leaves_its_contents_in_the_database(bench: Bench):
    calls = [
        Call("fetch_url", {"url": f"https://a.example/{SECRET}"}),
        Call("open_url", {"url": f"https://a.example/{SECRET}"}),
        Call("run_command", {"command": f"echo {SECRET}"}),
        Call("run_code", {"language": "bash", "code": f"echo {SECRET}"}),
        Call("search_files", {"path": ".", "query": SECRET, "search_in": "contents"}),
        Call("write_file", {"path": "a.md", "content": SECRET}),
        Call("type_text", {"text": SECRET}),
        Call("gibt_es_nicht", {"x": SECRET}),
    ]

    async def scenario(o: Orchestrator, client: Client) -> None:
        o.submit(client, f"{PERMIT} Los.", Profile.CHAT)
        while not client.done.is_set():
            for view in [e.step for e in client.events if isinstance(e, p.StepChanged)]:
                with suppress(RequestError):
                    o.decide(client, view.id, "deny")
            await asyncio.sleep(0.01)
        assert client.last(p.TaskFinished).state is TaskState.COMPLETED

    bench.run([[READS], [Requested(c) for c in calls], [SAYS], [SAYS]], scenario)
    assert len(bench.store.turns(1)[0].steps) == len(calls) + 1
    assert SECRET not in bench.saved()


def test_what_a_search_hides_is_asked_for_only_if_it_matters(bench: Bench):
    names = Requested(
        Call("search_files", {"path": ".", "query": "passwort.txt", "search_in": "names"})
    )
    lists = Requested(Call("list_directory", {"path": "."}))

    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, "Kannst du mal in die passwort.txt schauen?")
        assert "Soll ich in dieser Sitzung" in client.text()
        before = client.text().count("Soll ich")
        await ask(o, client, "Was liegt im Arbeitsordner?")
        assert client.text().count("Soll ich") == before

    bench.run([[names], [SAYS_NO], [lists], [TextDelta("Nichts.")]], scenario)
    result = bench.store.turns(1)[0].steps[0].result
    assert "es gibt sie also" in result and "passwort.txt" not in result


def test_nothing_is_offered_for_an_env_file(bench: Bench):
    (bench.work / ".env").write_text(ENV)
    reads = Requested(Call("read_file", {"path": ".env"}))
    finds = Requested(Call("search_files", {"path": ".", "query": ".env"}))

    async def scenario(o: Orchestrator, client: Client) -> None:
        await ask(o, client, "Schau in die .env")
        await ask(o, client, f"{PERMIT} Lies die .env")

    model = bench.run([[finds], [SAYS_NO], [reads], [SAYS_NO]], scenario)
    assert not any(SECRET in m.content for r in model.requests for m in r.messages)
    first, second = (turn.steps[0] for turn in bench.store.turns(1))
    assert "bleiben immer zu" in first.result
    assert second.state is StepState.DENIED
    assert not any("Soll ich" in turn.answer for turn in bench.store.turns(1))
