"""Titles that the user has given to conversations, and those that stay at the top."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"


def upgrade() -> None:
    op.add_column("sessions", sa.Column("title", sa.Text))
    op.add_column("sessions", sa.Column("pinned_at", sa.Text))
