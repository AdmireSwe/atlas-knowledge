"""Common PostgreSQL transaction settings for index operations and schema installation."""

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg.rows import TupleRow

CONNECT_TIMEOUT_SECONDS = 5
LOCK_TIMEOUT = "5s"
STATEMENT_TIMEOUT = "30s"


@contextmanager
def transaction(dsn: str, *, read_snapshot: bool = False) -> Iterator[psycopg.Connection[TupleRow]]:
    with psycopg.connect(dsn, connect_timeout=CONNECT_TIMEOUT_SECONDS) as conn:
        # Post-lock statements need a fresh view of a concurrent publisher or schema installer.
        if read_snapshot:
            # Hybrid lists and coverage checks must see the same active publications.
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            conn.read_only = True
        else:
            conn.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
        conn.execute(
            """SELECT set_config('lock_timeout', %s, true),
                      set_config('statement_timeout', %s, true)""",
            (LOCK_TIMEOUT, STATEMENT_TIMEOUT),
        )
        yield conn
