import fcntl
import json
import sqlite3
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import IO, Any

from alembic import command
from alembic.config import Config
from alembic.util import CommandError
from sqlalchemy import (
    Connection,
    Engine,
    create_engine,
    delete,
    event,
    func,
    insert,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.exc import SQLAlchemyError

from cgd.domain.errors import StorageError
from cgd.domain.models import (
    Fact,
    Group,
    GroupKind,
    Origin,
    Profile,
    SessionChange,
    SessionInfo,
    Step,
    StepState,
    Summary,
    TaskState,
    ToolCall,
    Turn,
    TurnRef,
)
from cgd.domain.passages import TURN_LABELS, Area, Hit, Passage, of_turn
from cgd.domain.schedule import Rule, Scheduled
from cgd.storage.schema import (
    documents,
    facts,
    groups,
    messages,
    passages,
    scheduled,
    sessions,
    summaries,
    tasks,
    tool_calls,
)


class SqliteStore:
    """`ConversationStore`, `Memory`, `Archive` and `Timetable` in one SQLite file, for one process
    at a time."""

    def __init__(self, data_dir: Path):
        self._path = data_dir / "cgd.db"
        try:
            data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self._lock = _lock(data_dir / "cgd.lock")
        except OSError as e:
            raise StorageError(f"Kein Zugriff auf {data_dir}: {e.strerror}") from e
        self._engine = _engine(self._path)
        try:
            with self._transaction() as db:
                _migrate(db)
                # Nothing can be running yet, so these were cut off by a crash.
                db.execute(
                    update(tasks)
                    .where(tasks.c.state == TaskState.RUNNING)
                    .values(state=TaskState.FAILED, finished_at=_now())
                )
                for old, new, result in (
                    (StepState.WAITING, StepState.DENIED, "Nicht ausgeführt: Dienst beendet."),
                    (StepState.RUNNING, StepState.UNKNOWN, "Unterbrochen, Ergebnis unbekannt."),
                ):
                    db.execute(
                        update(tool_calls)
                        .where(tool_calls.c.state == old)
                        .values(state=new, result=result, updated_at=_now())
                    )
                known = select(passages.c.task_id).where(passages.c.task_id.is_not(None))
                for (task_id,) in db.execute(select(tasks.c.id).where(tasks.c.id.not_in(known))):
                    _add_passages(db, task_id)
        except BaseException:
            self.close()
            raise

    def close(self) -> None:
        self._engine.dispose()
        self._lock.close()

    def begin_turn(
        self, session_id: int | None, question: str, profile: Profile, asked_at: datetime
    ) -> TurnRef:
        now = _iso(asked_at)
        with self._transaction() as db:
            if session_id is None:
                session_id = _insert(db, sessions, created_at=now)
            else:  # who goes on with it has not put it aside any more
                is_this = sessions.c.id == session_id
                db.execute(update(sessions).where(is_this).values(is_archived=False))
            task_id = _insert(
                db,
                tasks,
                session_id=session_id,
                profile=profile,
                state=TaskState.RUNNING,
                created_at=now,
            )
            _insert(db, messages, task_id=task_id, role="user", content=question, created_at=now)
        return TurnRef(session_id, task_id)

    def finish_turn(self, turn: TurnRef, answer: str, state: TaskState) -> None:
        now = _now()
        with self._transaction() as db:
            if answer:
                _insert(
                    db,
                    messages,
                    task_id=turn.turn_id,
                    role="assistant",
                    content=answer,
                    created_at=now,
                )
            db.execute(
                update(tasks).where(tasks.c.id == turn.turn_id).values(state=state, finished_at=now)
            )
            _add_passages(db, turn.turn_id)

    def turns(self, session_id: int) -> Sequence[Turn]:
        question, answer = messages.alias(), messages.alias()
        query = (
            select(
                tasks.c.id,
                question.c.content,
                func.coalesce(answer.c.content, ""),
                tasks.c.state,
                tasks.c.created_at,
            )
            .select_from(tasks)
            .join(question, (question.c.task_id == tasks.c.id) & (question.c.role == "user"))
            .outerjoin(answer, (answer.c.task_id == tasks.c.id) & (answer.c.role == "assistant"))
            .where(tasks.c.session_id == session_id)
            .order_by(tasks.c.id)
        )
        with self._transaction() as db:
            steps: dict[int, list[Step]] = {}
            for row in db.execute(
                select(tool_calls)
                .join(tasks, tasks.c.id == tool_calls.c.task_id)
                .where(tasks.c.session_id == session_id)
                .order_by(tool_calls.c.id)
            ):
                steps.setdefault(row.task_id, []).append(_step(row))
            return [
                Turn(i, q, a, TaskState(s), datetime.fromisoformat(at), tuple(steps.get(i, ())))
                for i, q, a, s, at in db.execute(query)
            ]

    def add_step(self, turn: TurnRef, step: Step) -> Step:
        now = _now()
        with self._transaction() as db:
            step_id = _insert(
                db,
                tool_calls,
                task_id=turn.turn_id,
                round=step.round,
                text_before=step.text_before,
                name=step.call.name,
                arguments=json.dumps(dict(step.call.arguments), ensure_ascii=False),
                title=step.title,
                detail=step.detail,
                state=step.state,
                result=step.result,
                undo=step.undo,
                origin=step.origin,
                links=json.dumps(step.links),
                created_at=now,
                updated_at=now,
            )
        return replace(step, id=step_id)

    def save_step(self, step: Step) -> None:
        now = _now()
        with self._transaction() as db:
            db.execute(
                update(tool_calls)
                .where(tool_calls.c.id == step.id)
                .values(
                    state=step.state,
                    result=step.result,
                    undo=step.undo,
                    origin=step.origin,
                    links=json.dumps(step.links),
                    undone_at=now if step.undone else None,
                    updated_at=now,
                )
            )

    def step(self, session_id: int, step_id: int) -> tuple[TurnRef, Step] | None:
        query = (
            select(tool_calls)
            .join(tasks, tasks.c.id == tool_calls.c.task_id)
            .where(tasks.c.session_id == session_id, tool_calls.c.id == step_id)
        )
        with self._transaction() as db:
            row = db.execute(query).first()
        return (TurnRef(session_id, row.task_id), _step(row)) if row else None

    def summary(self, session_id: int) -> Summary | None:
        query = (
            select(summaries.c.up_to_task_id, summaries.c.content)
            .where(summaries.c.session_id == session_id)
            .order_by(summaries.c.id.desc())
            .limit(1)
        )
        with self._transaction() as db:
            row = db.execute(query).first()
        return Summary(row[0], row[1]) if row else None

    def save_summary(self, session_id: int, summary: Summary) -> None:
        with self._transaction() as db:
            _insert(
                db,
                summaries,
                session_id=session_id,
                up_to_task_id=summary.up_to_turn,
                content=summary.text,
                created_at=_now(),
            )

    def sessions(self, limit: int, archived: bool | None = None) -> Sequence[SessionInfo]:
        first = tasks.alias()
        title = (
            select(messages.c.content)
            .join(first, first.c.id == messages.c.task_id)
            .where(first.c.session_id == tasks.c.session_id, messages.c.role == "user")
            .order_by(messages.c.id)
            .limit(1)
            .scalar_subquery()
        )
        sorted_into = sessions.c.pinned_at, sessions.c.section_id, sessions.c.project_id
        query = (
            select(
                tasks.c.session_id,
                func.coalesce(sessions.c.title, title).label("title"),
                sessions.c.title.is_not(None).label("is_custom"),
                sessions.c.pinned_at,
                sessions.c.section_id,
                sessions.c.project_id,
                sessions.c.is_unread,
                sessions.c.is_archived,
                func.max(tasks.c.created_at).label("last_active"),
                func.max(tasks.c.id).label("last"),
                func.count().label("turns"),
            )
            .join(sessions, sessions.c.id == tasks.c.session_id)
            .where(sessions.c.deleted_at.is_(None))
            .group_by(tasks.c.session_id)
            .order_by(func.coalesce(*sorted_into).is_(None), func.max(tasks.c.id).desc())
            .limit(limit)
        )
        if archived is not None:
            query = query.where(sessions.c.is_archived == archived)
        with self._transaction() as db:
            found = sorted(db.execute(query), key=lambda row: -row.last)
        return [
            SessionInfo(
                row.session_id,
                row.title,
                datetime.fromisoformat(row.last_active),
                row.turns,
                bool(row.is_custom),
                datetime.fromisoformat(row.pinned_at) if row.pinned_at else None,
                row.section_id,
                row.project_id,
                row.is_unread,
                row.is_archived,
            )
            for row in found
        ]

    def change_session(self, session_id: int, change: SessionChange) -> bool:
        values: dict[str, Any] = {**change}
        if "title" in change:
            values["title"] = change["title"] or None
        if "is_pinned" in change:
            # Who pins again does not move it.
            now = func.coalesce(sessions.c.pinned_at, _now())
            values["pinned_at"] = now if values.pop("is_pinned") else None
        with self._transaction() as db:
            is_known = select(sessions.c.id).where(sessions.c.id == session_id)
            if db.execute(is_known).first() is None:
                return False
            if values:
                db.execute(update(sessions).where(sessions.c.id == session_id).values(**values))
        if "title" in change:
            self._empty_log()  # of the title before
        return True

    def trash_session(self, session_id: int, is_trashed: bool) -> None:
        at = _now() if is_trashed else None
        with self._transaction() as db:
            db.execute(update(sessions).where(sessions.c.id == session_id).values(deleted_at=at))

    def trashed(self) -> Sequence[int]:
        with self._transaction() as db:
            return list(db.scalars(select(sessions.c.id).where(sessions.c.deleted_at.is_not(None))))

    def groups(self) -> Sequence[Group]:
        query = select(groups.c.id, groups.c.kind, groups.c.name).order_by(groups.c.id)
        with self._transaction() as db:
            return [Group(i, kind, name) for i, kind, name in db.execute(query)]

    def add_group(self, kind: GroupKind, name: str) -> Group:
        with self._transaction() as db:
            return Group(_insert(db, groups, kind=kind, name=name), kind, name)

    def rename_group(self, group_id: int, name: str) -> None:
        with self._transaction() as db:
            db.execute(update(groups).where(groups.c.id == group_id).values(name=name))
        self._empty_log()

    def delete_group(self, group_id: int) -> None:
        with self._transaction() as db:
            db.execute(delete(groups).where(groups.c.id == group_id))
        self._empty_log()

    def delete_session(self, session_id: int) -> None:
        with self._transaction() as db:
            db.execute(delete(sessions).where(sessions.c.id == session_id))
        self._empty_log()

    def facts(self) -> Sequence[Fact]:
        query = _FACTS.where(facts.c.replaced_by.is_(None)).order_by(facts.c.id)
        with self._transaction() as db:
            return [_fact(row) for row in db.execute(query)]

    def add_fact(self, text: str, turn_id: int | None, replaces: int | None) -> Fact:
        now = _now()
        source = "manual" if turn_id is None else "chat"
        with self._transaction() as db:
            fact_id = _insert(db, facts, text=text, source=source, task_id=turn_id, created_at=now)
            if replaces is not None:
                db.execute(
                    update(facts)
                    .where(facts.c.id == replaces, facts.c.replaced_by.is_(None))
                    .values(replaced_by=fact_id, replaced_at=now)
                )
            return _fact(db.execute(_FACTS.where(facts.c.id == fact_id)).one())

    def take_back(self, fact_id: int) -> bool:
        with self._transaction() as db:
            current = (facts.c.id == fact_id) & facts.c.replaced_by.is_(None)
            if db.execute(select(facts.c.id).where(current)).first() is None:
                return False
            db.execute(
                update(facts)
                .where(facts.c.replaced_by == fact_id)
                .values(replaced_by=None, replaced_at=None)
            )
            db.execute(delete(facts).where(facts.c.id == fact_id))
        self._empty_log()
        return True

    def delete_fact(self, fact_id: int) -> None:
        with self._transaction() as db:
            db.execute(delete(facts).where(facts.c.id == fact_id))
        self._empty_log()

    # Reminders and scheduled tasks

    def scheduled(self) -> Sequence[Scheduled]:
        with self._transaction() as db:
            found = [_scheduled(row) for row in db.execute(select(scheduled))]
        never = datetime.max.replace(tzinfo=UTC)
        return sorted(found, key=lambda entry: (entry.next_at or never, entry.id))

    def save_scheduled(self, entry: Scheduled) -> Scheduled:
        values = {
            "kind": entry.kind,
            "text": entry.text,
            "at": entry.rule.at.isoformat(),
            "day": entry.rule.day.isoformat() if entry.rule.day else None,
            "weekdays": json.dumps(entry.rule.weekdays),
            "month_day": entry.rule.month_day,
            "next_at": _iso(entry.next_at) if entry.next_at else None,
            "is_paused": entry.is_paused,
            "told_at": _iso(entry.told_at) if entry.told_at else None,
            "is_missed": entry.is_missed,
            "session_id": entry.session_id,
        }
        with self._transaction() as db:
            if not entry.id:
                return replace(entry, id=_insert(db, scheduled, **values))
            db.execute(update(scheduled).where(scheduled.c.id == entry.id).values(**values))
        return entry

    def delete_scheduled(self, number: int) -> None:
        with self._transaction() as db:
            db.execute(delete(scheduled).where(scheduled.c.id == number))
        self._empty_log()

    # Searching

    def conversations(
        self, since: datetime | None, until: datetime | None, without_turn: int | None, limit: int
    ) -> Sequence[SessionInfo]:
        found = [s for s in self.sessions(1_000_000) if not since or s.last_active >= since]
        with self._transaction() as db:
            begun = {
                row.id: datetime.fromisoformat(row.created_at)
                for row in db.execute(select(sessions.c.id, sessions.c.created_at))
            }
            current = db.scalar(select(tasks.c.session_id).where(tasks.c.id == without_turn))
        return [s for s in found if s.id != current and (not until or begun[s.id] < until)][:limit]

    def find_words(self, area: Area, words: Sequence[str], limit: int) -> Sequence[int]:
        if not words:
            return []
        wanted = " OR ".join('"' + word.replace('"', '""') + '"' for word in words)
        query = (
            _passages(area, passages.c.id)
            .join_from(passages, text("passage_words"), text("passage_words.rowid = passages.id"))
            .where(text("passage_words MATCH :wanted"))
            .order_by(text("bm25(passage_words)"))
            .limit(limit)
        )
        with self._transaction() as db:
            return [row[0] for row in db.execute(query, {"wanted": wanted})]

    def containing(self, term: str) -> Sequence[tuple[int, int]]:
        query = select(tasks.c.session_id, passages.c.id).join_from(
            passages, tasks, tasks.c.id == passages.c.task_id
        )
        values: dict[str, str] = {}
        if len(term) > 2 and not any(term in label.lower() for label in TURN_LABELS):
            query = query.join(
                text("passage_words"), text("passage_words.rowid = passages.id")
            ).where(text("passage_words MATCH :wanted"))
            values["wanted"] = '"' + term.replace('"', '""') + '"'
        else:
            # Too short for the index, or a part of the words that mark question and answer.
            said: Any = passages.c.text
            for label in TURN_LABELS:
                said = func.replace(said, label, " ")
            forms = {term, term.upper(), term.capitalize()}  # SQLite only knows a to z
            query = query.where(or_(*(said.contains(form, autoescape=True) for form in forms)))
        with self._transaction() as db:
            return [(session, passage) for session, passage in db.execute(query, values)]

    def vectors(self, area: Area, model: str) -> Sequence[tuple[int, bytes]]:
        query = _passages(area, passages.c.id, passages.c.vector)
        with self._transaction() as db:
            found = db.execute(query.where(passages.c.model == model))
            return [(row.id, row.vector) for row in found]

    def hits(self, ids: Sequence[int]) -> Sequence[Hit]:
        query = (
            select(passages, documents.c.path, tasks.c.session_id, tasks.c.created_at)
            .outerjoin(documents, documents.c.id == passages.c.document_id)
            .outerjoin(tasks, tasks.c.id == passages.c.task_id)
            .where(passages.c.id.in_(ids))
        )
        with self._transaction() as db:
            found = {row.id: _hit(row) for row in db.execute(query)}
        return [found[i] for i in ids if i in found]

    def without_vector(self, model: str, limit: int) -> Sequence[tuple[int, str]]:
        """The newest passages first, and conversations before documents."""
        # Not "!=", for which SQLite would read every passage instead of using the index.
        other = passages.c.model
        is_missing = other.is_(None) | (other < model) | (other > model)
        order = passages.c.task_id.is_(None), passages.c.id.desc()
        query = select(passages.c.id, passages.c.text).where(is_missing).order_by(*order)
        with self._transaction() as db:
            return [(i, t) for i, t in db.execute(query.limit(limit))]

    def save_vectors(self, model: str, vectors: Mapping[int, bytes]) -> None:
        with self._transaction() as db:
            for passage_id, vector in vectors.items():
                db.execute(
                    update(passages)
                    .where(passages.c.id == passage_id)
                    .values(vector=vector, model=model)
                )

    def documents(self) -> Mapping[str, tuple[int, int]]:
        columns = documents.c.path, documents.c.modified_ns, documents.c.size
        with self._transaction() as db:
            return {path: (modified, size) for path, modified, size in db.execute(select(*columns))}

    def save_document(
        self, path: str, modified_ns: int, size: int, found: Sequence[Passage], problem: str = ""
    ) -> None:
        with self._transaction() as db:
            db.execute(delete(documents).where(documents.c.path == path))
            document_id = _insert(
                db, documents, path=path, modified_ns=modified_ns, size=size, problem=problem
            )
            for passage in found:
                _insert(
                    db, passages, document_id=document_id, place=passage.place, text=passage.text
                )

    def remove_documents(self, paths: Iterable[str]) -> None:
        for path in paths:  # one by one, so that a question of the user never has to wait long
            with self._transaction() as db:
                db.execute(delete(documents).where(documents.c.path == path))
        self._empty_log()

    def passage_counts(self) -> tuple[int, int, int]:
        with self._transaction() as db:
            read = select(func.count()).select_from(documents).where(documents.c.problem == "")
            of_documents = passages.c.document_id.is_not(None)
            total = select(func.count()).select_from(passages)
            return (
                db.scalar(read) or 0,
                db.scalar(total.where(of_documents)) or 0,
                db.scalar(total.where(passages.c.model.is_(None))) or 0,
            )

    def _empty_log(self) -> None:
        # The log still contains the text until it has been written back and emptied.
        try:
            connection = self._engine.raw_connection()
            try:
                connection.cursor().execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                connection.close()
        except (SQLAlchemyError, sqlite3.Error) as e:
            raise StorageError(f"Gelöscht, aber Reste bleiben bis zum nächsten Start: {e}") from e

    @contextmanager
    def _transaction(self) -> Generator[Connection]:
        try:
            with self._engine.begin() as db:
                yield db
        except CommandError as e:
            raise StorageError(
                f"{self._path} passt nicht zu dieser Programmversion. "
                f"Wurde sie mit einer neueren Version angelegt? ({e})"
            ) from e
        except SQLAlchemyError as e:
            reason = getattr(e, "orig", None) or e
            raise StorageError(f"Datenbankfehler in {self._path}: {reason}") from e


def _passages(area: Area, *columns: Any) -> Any:
    if area.source == "documents":
        inside = select(documents.c.id)
        if area.folder:
            start = area.folder.rstrip("/") + "/"
            inside = inside.where(func.substr(documents.c.path, 1, len(start)) == start)
        return select(*columns).where(passages.c.document_id.in_(inside))
    trashed = select(sessions.c.id).where(sessions.c.deleted_at.is_not(None))
    wanted = select(tasks.c.id).where(tasks.c.session_id.not_in(trashed))
    if area.since:
        wanted = wanted.where(tasks.c.created_at >= _iso(area.since))
    if area.until:
        wanted = wanted.where(tasks.c.created_at < _iso(area.until))
    if area.without_turn is not None:
        is_current = tasks.c.id == area.without_turn
        current = select(tasks.c.session_id).where(is_current).scalar_subquery()
        wanted = wanted.where(tasks.c.session_id != func.coalesce(current, -1))
    return select(*columns).where(passages.c.task_id.in_(wanted))


def _add_passages(db: Connection, task_id: int) -> None:
    """In the same transaction as the answer, so that a conversation can be found at once."""
    found = db.execute(
        select(messages.c.role, messages.c.content).where(messages.c.task_id == task_id)
    )
    texts = {role: content for role, content in found}
    if "user" in texts:
        for passage in of_turn(texts["user"], texts.get("assistant", "")):
            _insert(db, passages, task_id=task_id, place=passage.place, text=passage.text)


def _hit(row: Any) -> Hit:
    at = datetime.fromisoformat(row.created_at) if row.created_at else None
    return Hit(
        row.id, row.text, row.place, row.path or "", row.session_id or 0, row.task_id or 0, at
    )


_FACTS = select(
    facts.c.id, facts.c.text, facts.c.source, tasks.c.session_id, facts.c.created_at
).select_from(facts.outerjoin(tasks, tasks.c.id == facts.c.task_id))


def _fact(row: Any) -> Fact:
    created_at = datetime.fromisoformat(row.created_at)
    return Fact(row.id, row.text, row.source, row.session_id, created_at)


def _scheduled(row: Any) -> Scheduled:
    def moment(text: str | None) -> datetime | None:
        return datetime.fromisoformat(text) if text else None

    day = date.fromisoformat(row.day) if row.day else None
    weekdays = tuple(json.loads(row.weekdays))
    rule = Rule(time.fromisoformat(row.at), day, weekdays, row.month_day)
    return Scheduled(
        row.id, row.kind, row.text, rule, moment(row.next_at), row.is_paused,
        moment(row.told_at), row.is_missed, row.session_id,
    )  # fmt: skip


def _step(row: Any) -> Step:
    return Step(
        id=row.id,
        round=row.round,
        text_before=row.text_before,
        call=ToolCall(row.name, json.loads(row.arguments)),
        title=row.title,
        detail=row.detail,
        state=StepState(row.state),
        result=row.result,
        undo=row.undo,
        undone=row.undone_at is not None,
        origin=Origin(row.origin),
        links=tuple(json.loads(row.links)),
    )


def _now() -> str:
    return _iso(datetime.now(UTC))


def _iso(time: datetime) -> str:
    return time.astimezone(UTC).isoformat(timespec="microseconds")


def _insert(db: Connection, table: Any, **values: Any) -> int:
    key = db.execute(insert(table).values(**values)).inserted_primary_key
    assert key is not None
    return key[0]


def _lock(path: Path) -> IO[bytes]:
    """The operating system releases this lock even if the process is killed."""
    file = path.open("ab")
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as e:
        file.close()
        raise StorageError("CGD läuft bereits in einem anderen Terminal.") from e
    return file


def _engine(path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{path}")

    # Python's driver would not open transactions around schema changes. Switching off its
    # handling and sending BEGIN ourselves makes migrations atomic as well.
    def on_connect(connection: Any, _record: Any) -> None:
        connection.isolation_level = None
        for pragma in (
            "journal_mode=WAL",
            "synchronous=FULL",
            "foreign_keys=ON",
            "secure_delete=ON",  # overwrites deleted text instead of only marking it as free
        ):
            connection.execute(f"PRAGMA {pragma}")

    def on_begin(connection: Connection) -> None:
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    event.listen(engine, "connect", on_connect)
    event.listen(engine, "begin", on_begin)
    return engine


def _migrate(db: Connection) -> None:
    config = Config()
    config.set_main_option("script_location", "cgd.storage:migrations")
    config.attributes["connection"] = db
    command.upgrade(config, "head")
