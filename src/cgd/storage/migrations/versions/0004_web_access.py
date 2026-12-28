"""Where tool results come from, and which addresses a search returned."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    op.add_column("tool_calls", sa.Column("origin", sa.Text, nullable=False, server_default=""))
    op.add_column("tool_calls", sa.Column("links", sa.Text, nullable=False, server_default="[]"))
    op.execute(
        "UPDATE tool_calls SET origin = 'private' WHERE state = 'ok' "
        "AND name IN ('list_directory', 'read_file', 'search_files')"
    )
