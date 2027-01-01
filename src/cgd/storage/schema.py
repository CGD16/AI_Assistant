from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Table,
    Text,
    false,
)

metadata = MetaData()

# Times are ISO 8601 in UTC, so that text order is time order.
sessions = Table(
    "sessions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("created_at", Text, nullable=False),
    Column("title", Text),  # given by the user; empty: the first question is the title
    Column("pinned_at", Text),
    Column("section_id", Integer, ForeignKey("groups.id", ondelete="SET NULL")),
    Column("project_id", Integer, ForeignKey("groups.id", ondelete="SET NULL")),
    Column("is_unread", Boolean, nullable=False, server_default=false()),
    Column("is_archived", Boolean, nullable=False, server_default=false()),
    Column("deleted_at", Text),  # hidden, and removed for good a few seconds later
    sqlite_autoincrement=True,
)

# What the user sorts conversations into. Each can have one section and one project.
groups = Table(
    "groups",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("name", Text, nullable=False),
    CheckConstraint("kind IN ('section', 'project')", name="known_kind"),
    sqlite_autoincrement=True,
)

tasks = Table(
    "tasks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("session_id", Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
    Column("profile", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Column("finished_at", Text),
    CheckConstraint("(state = 'running') = (finished_at IS NULL)", name="finished_has_time"),
    Index("ix_tasks_session", "session_id"),
    sqlite_autoincrement=True,
)

summaries = Table(
    "summaries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("session_id", Integer, ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False),
    Column("up_to_task_id", Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
    Column("content", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Index("ix_summaries_session", "session_id"),
    sqlite_autoincrement=True,
)

tool_calls = Table(
    "tool_calls",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("task_id", Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
    Column("round", Integer, nullable=False),
    Column("text_before", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("arguments", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("detail", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("result", Text, nullable=False),
    Column("undo", Text, nullable=False),
    Column("undone_at", Text),
    Column("origin", Text, nullable=False, server_default=""),
    Column("links", Text, nullable=False, server_default="[]"),
    Column("created_at", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
    Index("ix_tool_calls_task", "task_id"),
    sqlite_autoincrement=True,
)

messages = Table(
    "messages",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("task_id", Integer, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False),
    Column("role", Text, nullable=False),
    Column("content", Text, nullable=False),
    Column("created_at", Text, nullable=False),
    Index("ix_messages_task", "task_id"),
    sqlite_autoincrement=True,
)

# A changed fact is replaced by a new row. Deleting a fact also deletes what it had replaced.
facts = Table(
    "facts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("text", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("task_id", Integer, ForeignKey("tasks.id", ondelete="SET NULL")),
    Column("created_at", Text, nullable=False),
    Column("replaced_by", Integer, ForeignKey("facts.id", ondelete="CASCADE")),
    Column("replaced_at", Text),
    CheckConstraint("(replaced_by IS NULL) = (replaced_at IS NULL)", name="replaced_has_time"),
    Index("ix_facts_task", "task_id"),
    Index("ix_facts_replaced_by", "replaced_by"),
    sqlite_autoincrement=True,
)

documents = Table(
    "documents",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("path", Text, nullable=False, unique=True),
    Column("modified_ns", Integer, nullable=False),
    Column("size", Integer, nullable=False),
    Column("problem", Text, nullable=False),  # why it could not be read; empty: it could
    sqlite_autoincrement=True,
)

# Derived from messages and documents. The words are indexed in the virtual table `passage_words`,
# which triggers keep up to date.
passages = Table(
    "passages",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("task_id", Integer, ForeignKey("tasks.id", ondelete="CASCADE")),
    Column("document_id", Integer, ForeignKey("documents.id", ondelete="CASCADE")),
    Column("place", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("vector", LargeBinary),
    Column("model", Text),  # that made the vector
    CheckConstraint("(task_id IS NULL) != (document_id IS NULL)", name="one_source"),
    Index("ix_passages_task", "task_id"),
    Index("ix_passages_document", "document_id"),
    Index("ix_passages_model", "model"),
    sqlite_autoincrement=True,
)

# Reminders and tasks that are due at a certain time. `next_at` is calculated from the rule, whose
# time is the one of the user's clock.
scheduled = Table(
    "scheduled",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("text", Text, nullable=False),
    Column("at", Text, nullable=False),
    Column("day", Text),
    Column("weekdays", Text, nullable=False),
    Column("month_day", Integer, nullable=False),
    Column("next_at", Text),
    Column("is_paused", Boolean, nullable=False),
    Column("told_at", Text),
    Column("is_missed", Boolean, nullable=False),
    Column("session_id", Integer, ForeignKey("sessions.id", ondelete="SET NULL")),
    CheckConstraint("kind IN ('reminder', 'task')", name="known_kind"),
    Index("ix_scheduled_session", "session_id"),
    sqlite_autoincrement=True,
)
