"""The log file: enough to find an error, and nothing that somebody has written."""

import json
import logging
import stat
import threading
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any

import pytest
from test_orchestrator import END, Client, run, waiting_step, write

from cgd.app import main
from cgd.config import Settings
from cgd.domain import telemetry
from cgd.domain.errors import ModelTimeout, ToolError
from cgd.domain.models import ChatRequest as Request
from cgd.domain.models import (
    Finished,
    ModelEvent,
    Profile,
    TextDelta,
    ToolCall,
    ToolCallRequested,
)
from cgd.llm.fake import FakeModel
from cgd.llm.gateway import ModelGateway
from cgd.llm.ollama import _events  # pyright: ignore[reportPrivateUsage]
from cgd.orchestrator.service import Orchestrator
from cgd.storage import log_file, trace
from cgd.storage.log_file import entries, logging_to
from cgd.storage.store import SqliteStore

SECRET = "Geheimnis-Kaktus"


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    with logging_to(tmp_path / "logs"):
        yield tmp_path / "logs"


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteStore]:
    store = SqliteStore(tmp_path)
    yield store
    store.close()


def raw(folder: Path) -> str:
    return "".join(p.read_text() for p in folder.iterdir())


def found(folder: Path, event: str) -> list[dict[str, Any]]:
    return [e for e in entries(folder) if e["event"] == event]


def answer(store: SqliteStore, *script: list[Any], decide: str = "") -> None:
    """One answer, for a question and with tool calls that contain the secret."""

    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, None)
        o.submit(client, f"Was ist mit {SECRET}?", Profile.CHAT)
        if decide:
            o.decide(client, await waiting_step(client), decide)
        await client.finished()

    run(store, ModelGateway(FakeModel(*script), Settings()), scenario)


def test_an_answer_can_be_followed_without_its_words(folder: Path, store: SqliteStore):
    place = Settings().write_dir
    place.mkdir()
    (place / f"{SECRET}.txt").write_text("alt")
    calls = [TextDelta(f"Zu {SECRET}:"), write(f"{SECRET}.txt", SECRET), END]
    strange = [ToolCallRequested(ToolCall(SECRET, {"text": SECRET})), END]
    done = [TextDelta(f"Fertig, {SECRET}."), END]
    answer(store, calls, strange, *[done] * 4, decide="once")

    assert SECRET not in raw(folder) and "Kaktus" not in raw(folder)
    assert {e["task"] for e in entries(folder) if e["event"] != "message"} == {1}
    assert [e["tool"] for e in found(folder, "tool")] == ["write_file", "unknown"]
    assert [e["state"] for e in found(folder, "tool")] == ["ok", "error"]
    assert found(folder, "approval")[0]["decision"] == "once"
    model = found(folder, "model")
    assert len(model) >= 3 and model[0]["prompt_tokens"] == 10 and model[0]["profile"] == "chat"
    end = found(folder, "task.end")[0]
    assert (end["state"], end["steps"]) == ("completed", 2) and "failure" not in end

    told = trace.details(entries(folder), 1)
    for part in ("fertig nach", "Modell [chat]", "Werkzeug write_file", "Deine Antwort", "erlaubt"):
        assert part in told, told
    assert "unknown: " in trace.errors(entries(folder))
    assert "     1  " in trace.overview(entries(folder))


def test_a_failed_answer_names_the_error(folder: Path, store: SqliteStore):
    class Slow:
        async def stream(self, request: Request) -> AsyncGenerator[ModelEvent]:
            raise ModelTimeout(f"Zu lange für {SECRET}")
            yield END

    async def scenario(o: Orchestrator) -> None:
        client = Client()
        o.attach(client, None)
        o.submit(client, SECRET, Profile.CHAT)
        await client.finished()

    run(store, ModelGateway(Slow(), Settings()), scenario)
    assert found(folder, "model")[0]["outcome"] == "ModelTimeout"
    assert found(folder, "task.end")[0]["failure"] == "ModelTimeout"
    assert "Gescheitert mit ModelTimeout" in trace.details(entries(folder), 1)
    assert "Modell: ModelTimeout" in trace.errors(entries(folder)) and SECRET not in raw(folder)


def fail() -> None:
    try:
        int(SECRET)
    except ValueError as e:
        raise ToolError(f"{SECRET} ist keine Zahl", "BAD_NUMBER") from e


def test_errors_are_saved_with_their_place_but_without_their_text(folder: Path):
    try:
        fail()
    except ToolError as e:
        logging.getLogger("cgd.test").error(
            "Reading %s failed %s times: %s", SECRET, 3, e, exc_info=e
        )
    entry = found(folder, "message")[0]
    assert entry["message"] == "Reading %s failed %s times: %s"
    assert entry["values"] == ["(16 Zeichen)", 3, "ToolError [BAD_NUMBER]"]
    assert entry["error"] == "ToolError [BAD_NUMBER]"
    assert "test_log_file.py" in entry["at"][0] and "verursacht durch ValueError" in entry["at"]
    assert SECRET not in raw(folder)


def test_ready_made_messages_of_libraries_and_sentences_are_left_out(folder: Path):
    logging.getLogger("library").warning(f"Could not open {SECRET}")
    telemetry.note("test", tool="read_file", other=f"Der Satz mit {SECRET}", nothing=None)
    telemetry.note("test", path=f"/home/{SECRET}", address=f"{SECRET}.example/a")
    assert SECRET not in raw(folder)
    first = found(folder, "test")[0]
    assert first["tool"] == "read_file" and "nothing" not in first


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_thread_that_dies_is_noticed(folder: Path):
    thread = threading.Thread(target=fail)
    thread.start()
    thread.join()
    assert found(folder, "message")[0]["error"] == "ToolError [BAD_NUMBER]"


def test_notes_need_a_log_file_and_leave_the_rest_alone(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
):
    before = threading.excepthook
    telemetry.note("nobody")
    with logging_to(tmp_path / "logs"):
        telemetry.note("somebody")
    telemetry.note("nobody")
    assert [e["event"] for e in entries(tmp_path / "logs")] == ["somebody"]
    assert threading.excepthook is before
    (tmp_path / "file").write_text("")
    with logging_to(tmp_path / "file"):
        telemetry.note("works anyway")


def test_the_file_is_private_and_does_not_grow_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(log_file, "MAX_BYTES", 2000)
    with logging_to(tmp_path / "logs"):
        for number in range(400):
            telemetry.note("test", number=number)
    files = list((tmp_path / "logs").iterdir())
    assert len(files) == log_file.OLD_FILES + 1
    assert all(stat.S_IMODE(f.stat().st_mode) == 0o600 for f in files)
    assert sum(f.stat().st_size for f in files) < 2000 * len(files) + 200
    numbers = [e["number"] for e in entries(tmp_path / "logs")]
    assert numbers == sorted(numbers) and numbers[-1] == 399


def test_damaged_lines_are_skipped(tmp_path: Path):
    lines = ['{"event": "a"}', '{"event": "b', "[1]", '{"event": "c"}']
    (tmp_path / log_file.NAME).write_text("\n".join(lines))
    assert [e["event"] for e in entries(tmp_path)] == ["a", "c"]


def test_ollama_tells_how_long_loading_and_reading_took():
    done = {"done": True, "load_duration": 2_000_000_000, "prompt_eval_duration": 500_000_000}
    assert _events(done) == [Finished("stop", 0, 0, 0, load_s=2, read_s=0.5)]


def test_an_answer_that_never_ended_is_shown_as_such():
    started = {"time": "2027-01-01T10:00:00+01:00", "event": "task.start", "task": 7}
    assert "abgestürzt" in trace.overview([started])
    assert "abgestürzt" in trace.details([started], 7)
    assert "nichts mehr" in trace.details([started], 8)
    assert "Noch keine" in trace.overview([]) and "Keine Fehler" in trace.errors([])


def test_a_cold_start_of_the_model_stands_out():
    entry = {"event": "model", "task": 1, "profile": "chat", "outcome": "stop", "seconds": 9.5,
             "prompt_tokens": 6000, "output_tokens": 88, "tokens_per_second": 46.2,
             "load_s": 7.1, "queue_s": 0.0, "read_s": 1.25}  # fmt: skip
    told = trace.details([entry], 1)
    assert "9,5 s" in told and "Modell laden 7,1 s" in told and "Lesen 1,2 s" in told
    assert "GPU" not in told


def test_the_command_reads_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    with logging_to(Settings().data_dir / "logs"):
        telemetry.note("task.start", task=3, session=1)
        telemetry.note("task.end", task=3, state="cancelled", seconds=2.0, steps=0)
    for arguments, expected in ((["trace"], "abgebrochen"), (["trace", "3"], "Antwort 3 vom"),
                                (["trace", "--errors"], "Keine Fehler")):  # fmt: skip
        monkeypatch.setattr("sys.argv", ["cgd", *arguments])
        main()
        assert expected in capsys.readouterr().out


def test_every_line_is_json(folder: Path):
    telemetry.note("test", text="a\nb")
    logging.getLogger("cgd.x").warning("Zwei\nZeilen")
    assert len([json.loads(line) for line in raw(folder).splitlines()]) == 2
