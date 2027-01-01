"""Sections and projects for conversations, the archive, unread marks and undoing a deletion."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"


def upgrade() -> None:
    op.create_table(
        "groups",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.CheckConstraint("kind IN ('section', 'project')", name="known_kind"),
        sqlite_autoincrement=True,
    )
    for name in ("section_id", "project_id"):
        # Alembic cannot add a column with a foreign key to SQLite, although SQLite can.
        op.execute(
            f"ALTER TABLE sessions ADD COLUMN {name} INTEGER "
            "REFERENCES groups(id) ON DELETE SET NULL"
        )
    for name in ("is_unread", "is_archived"):
        column = sa.Column(name, sa.Boolean, nullable=False, server_default=sa.false())
        op.add_column("sessions", column)
    op.add_column("sessions", sa.Column("deleted_at", sa.Text))
