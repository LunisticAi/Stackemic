"""Alembic environment of this Stackemic project.

The alembic command imports the application below. A Stackemic start passes its own application
and an open connection in config.attributes, and does not reconfigure logging.
"""

from logging.config import fileConfig

from alembic import context
from stackemic.migrations import connect, load_application, stackemic_metadata, stackemic_options

config = context.config
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)

app = load_application(config, "mcp_cli_entrypoints.app:api")
target_metadata = stackemic_metadata(app)

with connect(config, app) as connection:
    context.configure(
        connection=connection, target_metadata=target_metadata, **stackemic_options(app)
    )
    with context.begin_transaction():
        context.run_migrations()
