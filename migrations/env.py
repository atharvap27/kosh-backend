"""Alembic. `python -m kosh migrate` calls it with the address in the configuration."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from kosh.core.database import make_engine


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=None, version_table_schema="kosh_migrations")
    with context.begin_transaction():
        connection.exec_driver_sql("create schema if not exists kosh_migrations")
        # Two servers that start together must not migrate together.
        connection.exec_driver_sql("select pg_advisory_xact_lock(5610)")
        context.run_migrations()


async def run() -> None:
    engine = make_engine(context.config.attributes["address"], connections=0)
    async with engine.connect() as connection:
        await connection.run_sync(migrate)
        await connection.commit()
    await engine.dispose()


asyncio.run(run())
