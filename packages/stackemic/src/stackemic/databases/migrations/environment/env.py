"""Alembic environment of a Stackemic project that has no migrations/env.py of its own.

It does what the env.py template of stackemic migrate init does, with the migration target and the
connection that Stackemic passes, so it imports nothing above the database layer.
"""

from alembic import context

from stackemic.databases.migrations.config import TARGET_ATTRIBUTE
from stackemic.databases.migrations.env_support import target_connection, target_options

config = context.config
target = config.attributes[TARGET_ATTRIBUTE]

with target_connection(config, target) as connection:
    context.configure(
        connection=connection, target_metadata=target.metadata, **target_options(target)
    )
    with context.begin_transaction():
        context.run_migrations()
