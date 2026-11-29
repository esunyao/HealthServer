"""PostgreSQL connection pool lifecycle, query helpers, and schema readiness."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .migrations import SCHEMA


class DatabasePool:
    """Manage a psycopg ConnectionPool and provide dict-row query helpers."""

    def __init__(self, database_url: str, *, pool: Any | None = None) -> None:
        self._pool = pool or ConnectionPool(
            conninfo=database_url,
            min_size=1,
            max_size=10,
            open=False,
            kwargs={"row_factory": dict_row},
        )

    @property
    def raw_pool(self) -> Any:
        return self._pool

    def open(self) -> None:
        self._pool.open(wait=True)

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self._pool.connection() as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[Any]:
        with self._pool.connection() as conn:
            with conn.transaction():
                yield conn

    @staticmethod
    def fetch_one(
        connection: Any, query: str, params: tuple[Any, ...] = ()
    ) -> dict[str, Any] | None:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(query, params)
            return cursor.fetchone()

    @staticmethod
    def fetch_all(
        connection: Any, query: str, params: tuple[Any, ...] = ()
    ) -> list[dict[str, Any]]:
        with connection.cursor(row_factory=dict_row) as cursor:
            cursor.execute(query, params)
            return cursor.fetchall()

    def health_check(self) -> bool:
        with self.connection() as conn:
            row = self.fetch_one(conn, "SELECT 1 AS ready")
        return bool(row and row["ready"] == 1)

    def assert_schema_ready(self) -> None:
        with self.connection() as conn:
            row = self.fetch_one(
                conn,
                f"""
                SELECT to_regclass('{SCHEMA}.schema_migrations') AS ledger,
                       to_regclass('{SCHEMA}.agent_threads') AS threads,
                       to_regclass('{SCHEMA}.agent_runs') AS runs
                """,
            )
        if row is None or any(
            row[name] is None for name in ("ledger", "threads", "runs")
        ):
            raise RuntimeError("NutriAthenaAgent 数据库迁移尚未应用")
