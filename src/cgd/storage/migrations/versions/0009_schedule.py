"""Reminders and scheduled tasks."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"


def upgrade() -> None:
    op.create_table(
        "scheduled",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("kind", sa.Text, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("at", sa.Text, nullable=False),
        sa.Column("day", sa.Text),
        sa.Column("weekdays", sa.Text, nullable=False),
        sa.Column("month_day", sa.Integer, nullable=False),
        sa.Column("next_at", sa.Text),
        sa.Column("is_paused", sa.Boolean, nullable=False),
        sa.Column("told_at", sa.Text),
        sa.Column("is_missed", sa.Boolean, nullable=False),
        sa.Column("session_id", sa.Integer, sa.ForeignKey("sessions.id", ondelete="SET NULL")),
        sa.CheckConstraint("kind IN ('reminder', 'task')", name="known_kind"),
        sa.Index("ix_scheduled_session", "session_id"),
        sqlite_autoincrement=True,
    )
