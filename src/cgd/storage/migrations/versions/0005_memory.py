"""What the user asked the assistant to remember."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.create_table(
        "facts",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("text", sa.Text, nullable=False),
        sa.Column("source", sa.Text, nullable=False),
        sa.Column("task_id", sa.Integer, sa.ForeignKey("tasks.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("replaced_by", sa.Integer, sa.ForeignKey("facts.id", ondelete="CASCADE")),
        sa.Column("replaced_at", sa.Text),
        sa.CheckConstraint(
            "(replaced_by IS NULL) = (replaced_at IS NULL)", name="replaced_has_time"
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_facts_task", "facts", ["task_id"])
    op.create_index("ix_facts_replaced_by", "facts", ["replaced_by"])
