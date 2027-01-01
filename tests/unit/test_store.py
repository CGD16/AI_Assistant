import sqlite3
import stat
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from cgd.domain.errors import StorageError
from cgd.domain.models import Origin, Profile, Step, Summary, TaskState, ToolCall
from cgd.storage.schema import metadata
from cgd.storage.store import SqliteStore

WRITER = """
import sys
from datetime import UTC, datetime
from pathlib import Path
from cgd.domain.models import Profile, Summary, TaskState
from cgd.storage.store import SqliteStore
store = SqliteStore(Path(sys.argv[1]))
session = None
for i in range(1_000_000):
    ref = store.begin_turn(session, f"F{i}", Profile.CHAT, datetime.now(UTC))
    session = ref.session_id
    store.finish_turn(ref, f"A{i}" * 500, TaskState.COMPLETED)
    print(i, flush=True)
"""


@pytest.mark.parametrize("delay", [0.0, 0.03, 0.11])
def test_killed_process_loses_no_finished_turn(tmp_path: Path, delay: float):
    args = [sys.executable, "-c", WRITER, str(tmp_path)]
    with subprocess.Popen(args, stdout=subprocess.PIPE, text=True) as writer:
        assert writer.stdout
        writer.stdout.readline()
        time.sleep(delay)
        writer.kill()
        confirmed = 1 + len(writer.stdout.read().splitlines())

    store = SqliteStore(tmp_path)
    turns = store.turns(1)
    store.close()
    done = [t for t in turns if t.state is TaskState.COMPLETED]
    assert len(done) >= confirmed
    assert [(t.question, t.answer) for t in done] == [
        (f"F{i}", f"A{i}" * 500) for i in range(len(done))
    ]
    # At most the turn that was being written is incomplete, and it is no longer "running".
    assert [(t.answer, t.state) for t in turns[len(done) :]] in ([], [("", TaskState.FAILED)])
    with sqlite3.connect(tmp_path / "cgd.db") as db:
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)


def test_sessions_are_ordered_by_last_use(tmp_path: Path):
    store = SqliteStore(tmp_path)
    first = store.begin_turn(None, "erste", Profile.CHAT, datetime.now(UTC))
    store.finish_turn(first, "a", TaskState.COMPLETED)
    store.finish_turn(
        store.begin_turn(None, "zweite", Profile.CHAT, datetime.now(UTC)), "b", TaskState.COMPLETED
    )
    store.begin_turn(first.session_id, "nochmal", Profile.CHAT, datetime.now(UTC))
    assert [(s.title, s.turns) for s in store.sessions(10)] == [("erste", 2), ("zweite", 1)]
    assert len(store.sessions(1)) == 1
    store.close()


def test_newest_summary_counts(tmp_path: Path):
    store = SqliteStore(tmp_path)
    ref = store.begin_turn(None, "F", Profile.CHAT, datetime.now(UTC))
    assert store.summary(ref.session_id) is None
    store.save_summary(ref.session_id, Summary(ref.turn_id, "alt"))
    store.save_summary(ref.session_id, Summary(ref.turn_id, "neu"))
    assert store.summary(ref.session_id) == Summary(ref.turn_id, "neu")
    store.close()


def test_only_one_process_and_private_directory(tmp_path: Path):
    data = tmp_path / "data"
    store = SqliteStore(data)
    assert stat.S_IMODE(data.stat().st_mode) == 0o700
    with pytest.raises(StorageError, match="läuft bereits"):
        SqliteStore(data)
    store.close()
    SqliteStore(data).close()


def is_declared(_: object, name: str | None, *__: object) -> bool:
    return not (name or "").startswith("passage_words")


def test_migrations_produce_the_declared_schema(tmp_path: Path):
    SqliteStore(tmp_path).close()
    engine = create_engine(f"sqlite:///{tmp_path / 'cgd.db'}")
    with engine.connect() as db:
        # Alembic cannot describe virtual tables and the tables that belong to them.
        assert (
            compare_metadata(
                MigrationContext.configure(db, opts={"include_object": is_declared}), metadata
            )
            == []
        )
    engine.dispose()


def test_unusable_databases_are_reported(tmp_path: Path):
    (tmp_path / "cgd.db").write_text("das ist keine Datenbank" * 100)
    with pytest.raises(StorageError, match="Datenbankfehler"):
        SqliteStore(tmp_path)

    newer = tmp_path / "newer"
    SqliteStore(newer).close()
    with sqlite3.connect(newer / "cgd.db") as db:
        db.execute("UPDATE alembic_version SET version_num = '9999'")
    with pytest.raises(StorageError, match="neueren Version"):
        SqliteStore(newer)


def test_files_read_before_the_upgrade_count_as_private(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'cgd.db'}")
    config = Config()
    config.set_main_option("script_location", "cgd.storage:migrations")
    with engine.begin() as db:
        config.attributes["connection"] = db
        command.upgrade(config, "0003")
        now = "'2026-12-01T10:00:00.000000+00:00'"
        db.exec_driver_sql(f"INSERT INTO sessions VALUES (1, {now})")
        db.exec_driver_sql(f"INSERT INTO tasks VALUES (1, 1, 'chat', 'completed', {now}, {now})")
        db.exec_driver_sql(f"INSERT INTO messages VALUES (1, 1, 'user', 'F', {now})")
        for i, (name, state) in enumerate(
            [("read_file", "ok"), ("read_file", "error"), ("write_file", "ok")], 1
        ):
            db.exec_driver_sql(
                f"INSERT INTO tool_calls VALUES "
                f"({i}, 1, 0, '', '{name}', '{{}}', 't', '', '{state}', '', '', NULL, {now}, {now})"
            )
    engine.dispose()
    store = SqliteStore(tmp_path)
    turn = store.turns(1)[0]
    assert [s.origin for s in turn.steps] == [Origin.PRIVATE, Origin.NONE, Origin.NONE]
    assert turn.asked_at == datetime(2026, 12, 1, 10, tzinfo=UTC)
    changed = replace(turn.steps[2], origin=Origin.WEB, links=("https://a.example/ä",))
    store.save_step(changed)
    assert store.turns(1)[0].steps[2] == changed
    store.close()


def test_deleted_session_leaves_no_traces(tmp_path: Path):
    store = SqliteStore(tmp_path)
    for name in ("GEHEIMNIS", "BLEIBT"):
        ref = store.begin_turn(None, f"{name} Frage", Profile.CHAT, datetime.now(UTC))
        call = ToolCall("read_file", {"path": name})
        store.add_step(ref, Step(0, 0, name, call, title=name, result=name * 3000))
        store.finish_turn(ref, f"{name} Antwort", TaskState.COMPLETED)
        store.save_summary(ref.session_id, Summary(ref.turn_id, f"{name} kurz"))
    store.delete_session(1)
    # While the service is still running, not only after it has been closed.
    files = b"".join(p.read_bytes() for p in tmp_path.glob("cgd.db*"))
    assert b"GEHEIMNIS" not in files and b"BLEIBT" in files
    assert not store.turns(1) and store.summary(1) is None
    assert [s.id for s in store.sessions(10)] == [2] and store.turns(2)[0].steps
    assert store.begin_turn(None, "neu", Profile.CHAT, datetime.now(UTC)).session_id == 3
    store.close()


def test_titles_and_pins_stay_after_a_restart(tmp_path: Path):
    store = SqliteStore(tmp_path)
    ids = [
        store.begin_turn(None, text, Profile.CHAT, datetime.now(UTC)).session_id
        for text in ("eins", "zwei", "drei")
    ]
    assert store.change_session(ids[0], "Mein Titel", True)
    assert not store.change_session(99, "x", True)
    first = store.sessions(10)[-1].pinned_at
    assert first and store.change_session(ids[0], None, True)  # again: stays where it is
    store.close()
    store = SqliteStore(tmp_path)
    found = store.sessions(10)
    assert [(s.title, s.title_is_custom) for s in found] == [
        *(("drei", False), ("zwei", False), ("Mein Titel", True)),
    ]
    assert found[-1].pinned_at == first
    assert [s.id for s in store.sessions(2)] == [ids[2], ids[0]]  # pinned ones are never left out
    store.change_session(ids[0], "", False)
    assert (store.sessions(10)[-1].title, store.sessions(10)[-1].pinned_at) == ("eins", None)
    store.close()
