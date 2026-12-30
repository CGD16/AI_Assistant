"""Passages of conversations and documents, to be found by words and by meaning."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("path", sa.Text, nullable=False, unique=True),
        sa.Column("modified_ns", sa.Integer, nullable=False),
        sa.Column("size", sa.Integer, nullable=False),
        sa.Column("problem", sa.Text, nullable=False),
        sqlite_autoincrement=True,
    )
    op.create_table(
        "passages",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("tasks.id", ondelete="CASCADE")),
        sa.Column("document_id", sa.Integer, sa.ForeignKey("documents.id", ondelete="CASCADE")),
        sa.Column("place", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("vector", sa.LargeBinary),
        sa.Column("model", sa.Text),
        sa.CheckConstraint("(task_id IS NULL) != (document_id IS NULL)", name="one_source"),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_passages_task", "passages", ["task_id"])
    op.create_index("ix_passages_document", "passages", ["document_id"])
    op.create_index("ix_passages_model", "passages", ["model"])
    # Parts of three letters also find "Versicherung" inside "Krankenversicherung".
    op.execute(
        "CREATE VIRTUAL TABLE passage_words USING fts5(text, content='passages', "
        "content_rowid='id', tokenize='trigram remove_diacritics 1')"
    )
    # Otherwise, deleted words would stay in the index until it is merged.
    op.execute("INSERT INTO passage_words(passage_words, rank) VALUES ('secure-delete', 1)")
    op.execute(
        "CREATE TRIGGER passages_added AFTER INSERT ON passages BEGIN "
        "INSERT INTO passage_words(rowid, text) VALUES (new.id, new.text); END"
    )
    op.execute(
        "CREATE TRIGGER passages_deleted AFTER DELETE ON passages BEGIN "
        "INSERT INTO passage_words(passage_words, rowid, text) "
        "VALUES ('delete', old.id, old.text); END"
    )
