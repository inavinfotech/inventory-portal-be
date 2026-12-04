import asyncio
from typing import Optional

from sqlalchemy import event
from sqlalchemy.engine import Engine

try:
    import aiosqlite  # type: ignore
except ImportError:
    aiosqlite = None


SQLITE_PRAGMAS = (
    "PRAGMA journal_mode=WAL;",
    "PRAGMA synchronous=NORMAL;",
    "PRAGMA busy_timeout=5000;",
    "PRAGMA foreign_keys=ON;",
    "PRAGMA cache_size=-64000;",
)


def configure_sqlite_engine(engine: Engine) -> None:
    """Attach WAL + busy_timeout + FK pragmas once per SQLAlchemy SQLite connection."""
    url_str = str(engine.url)
    if not url_str.startswith("sqlite"):
        return

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        try:
            for stmt in SQLITE_PRAGMAS:
                cursor.execute(stmt)
        finally:
            cursor.close()


class AiosqlitePool:
    """Persistent WAL-tuned aiosqlite connection wrapper for async portals."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn: Optional["aiosqlite.Connection"] = None
        self._lock = asyncio.Lock()

    async def get_connection(self) -> "aiosqlite.Connection":
        if aiosqlite is None:
            raise RuntimeError("aiosqlite is not installed in this environment")
        if self._conn is None:
            async with self._lock:
                if self._conn is None:
                    conn = await aiosqlite.connect(self.db_path, timeout=15.0)
                    conn.row_factory = aiosqlite.Row
                    for stmt in SQLITE_PRAGMAS:
                        await conn.execute(stmt)
                    await conn.commit()
                    self._conn = conn
        return self._conn

    async def close(self) -> None:
        if self._conn is not None:
            async with self._lock:
                if self._conn is not None:
                    await self._conn.close()
                    self._conn = None

