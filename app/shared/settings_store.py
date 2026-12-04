import json
from typing import Any, Dict

from sqlalchemy import text
from sqlalchemy.orm import Session


def ensure_system_settings_table_sync(db: Session) -> None:
    db.execute(
        text(
            """
            CREATE TABLE IF NOT EXISTS system_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
    )
    db.commit()


def get_settings_map_sync(db: Session, defaults: Dict[str, Any]) -> Dict[str, Any]:
    ensure_system_settings_table_sync(db)
    rows = db.execute(text("SELECT key, value FROM system_settings")).fetchall()
    result = dict(defaults)
    for k, raw in rows:
        try:
            result[k] = json.loads(raw)
        except Exception:
            result[k] = raw
    return result


def upsert_settings_map_sync(db: Session, updates: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    ensure_system_settings_table_sync(db)
    for k, val in updates.items():
        serialized = json.dumps(val)
        db.execute(
            text(
                """
                INSERT INTO system_settings (key, value, updated_at)
                VALUES (:key, :value, datetime('now'))
                ON CONFLICT(key) DO UPDATE SET value = :value, updated_at = datetime('now')
                """
            ),
            {"key": k, "value": serialized},
        )
    db.commit()
    return get_settings_map_sync(db, defaults)


async def ensure_system_settings_table_async(conn) -> None:
    await conn.execute(
        """
        CREATE TABLE IF NOT EXISTS system_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    await conn.commit()


async def get_settings_map_async(conn, defaults: Dict[str, Any]) -> Dict[str, Any]:
    await ensure_system_settings_table_async(conn)
    async with conn.execute("SELECT key, value FROM system_settings") as cur:
        rows = await cur.fetchall()
    result = dict(defaults)
    for k, raw in rows:
        try:
            result[k] = json.loads(raw)
        except Exception:
            result[k] = raw
    return result


async def upsert_settings_map_async(conn, updates: Dict[str, Any], defaults: Dict[str, Any]) -> Dict[str, Any]:
    await ensure_system_settings_table_async(conn)
    for k, val in updates.items():
        serialized = json.dumps(val)
        await conn.execute(
            """
            INSERT INTO system_settings (key, value, updated_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')
            """,
            (k, serialized),
        )
    await conn.commit()
    return await get_settings_map_async(conn, defaults)

