"""Transactions. PostgreSQL shows only the rows of the restaurant that the transaction is for."""

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

LOCAL_HOSTS = {"localhost", "127.0.0.1", "db"}


class Transaction:
    """Runs SQL with named values, such as `select * from menu.dishes where id = :id`."""

    def __init__(self, connection: AsyncConnection) -> None:
        self._connection = connection

    async def all(self, sql: str, **values: object) -> Sequence[Row[Any]]:
        return (await self._connection.execute(text(sql), values)).all()

    async def one(self, sql: str, **values: object) -> Row[Any] | None:
        return (await self._connection.execute(text(sql), values)).first()

    async def value(self, sql: str, **values: object) -> Any:
        return (await self._connection.execute(text(sql), values)).scalar()

    async def run(self, sql: str, **values: object) -> int:
        """Returns how many rows changed."""
        return (await self._connection.execute(text(sql), values)).rowcount

    async def run_each(self, sql: str, rows: Sequence[Mapping[str, object]]) -> None:
        if rows:
            await self._connection.execute(text(sql), [dict(row) for row in rows])

    async def enter_restaurant(self, restaurant_id: UUID) -> None:
        """From here to the end of the transaction, only this restaurant's rows exist."""
        await self.run("select set_config('kosh.restaurant', :id, true)", id=str(restaurant_id))


class Database:
    def __init__(self, url: str, connections: int = 5) -> None:
        self.engine = make_engine(url, connections)

    @asynccontextmanager
    async def transaction(self, restaurant_id: UUID | None = None) -> AsyncIterator[Transaction]:
        async with self.engine.begin() as connection:
            transaction = Transaction(connection)
            if restaurant_id:
                await transaction.enter_restaurant(restaurant_id)
            yield transaction

    async def answers(self) -> bool:
        try:
            async with self.transaction() as tx:
                return bool(await tx.value("select true"))
        except SQLAlchemyError, OSError:
            return False

    async def close(self) -> None:
        await self.engine.dispose()


def make_engine(address: str, connections: int = 5) -> AsyncEngine:
    """Takes an address as Supabase shows it. With 0 connections, nothing is kept open."""
    url = make_url(address).set(drivername="postgresql+asyncpg", query={})
    options: dict[str, Any] = {
        "connect_args": {} if url.host in LOCAL_HOSTS else {"ssl": "require"},
        # Otherwise an error in the log would show names, mobile numbers and hashes.
        "hide_parameters": True,
    }
    if connections == 0:
        return create_async_engine(url, **options, poolclass=NullPool)
    return create_async_engine(
        url, **options, pool_size=connections, max_overflow=0, pool_pre_ping=True, pool_recycle=1800
    )


async def know_sizes(address: str) -> None:
    """PostgreSQL plans badly for a table that was just filled, until it looks at it by itself. Needs the role that owns the tables."""
    engine = make_engine(address, connections=0)
    async with engine.begin() as connection:
        unknown = await connection.exec_driver_sql(
            "select oid::regclass::text from pg_class where relkind = 'r' and reltuples = -1"
            " and relowner = (select oid from pg_roles where rolname = current_user) and pg_relation_size(oid) > 0"
        )
        for (table,) in unknown.all():
            await connection.exec_driver_sql(f"analyze {table}")
    await engine.dispose()
