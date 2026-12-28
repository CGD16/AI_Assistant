"""Run by Alembic. The connection comes from `cgd.storage.store`."""

from alembic import context

from cgd.storage.schema import metadata

context.configure(connection=context.config.attributes["connection"], target_metadata=metadata)
with context.begin_transaction():
    context.run_migrations()
