"""Хранилище (SQLite через aiosqlite): цели, наблюдения, последний снимок/статус, исходящая очередь.

Состояние детектора и очередь уведомлений переживают перезапуск процесса (ТЗ §8).
"""

from __future__ import annotations

from datetime import datetime, timezone

import aiosqlite

from .models import (
    EventType,
    Goal,
    OutboxItem,
    ShowStatus,
    StoredState,
    Watch,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS goals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     INTEGER NOT NULL,
    show_id     TEXT    NOT NULL,
    show_name   TEXT    NOT NULL,
    criterion   TEXT    NOT NULL DEFAULT 'any',
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS watches (
    goal_id        INTEGER NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
    show_id        TEXT    NOT NULL,
    event_id       TEXT    NOT NULL,
    begin_date_utc TEXT,
    t0_utc         TEXT,
    PRIMARY KEY (goal_id, event_id)
);
CREATE TABLE IF NOT EXISTS state (
    event_id          TEXT PRIMARY KEY,
    show_id           TEXT NOT NULL,
    status            TEXT NOT NULL,
    free_count        INTEGER NOT NULL,
    last_event_type   TEXT,
    last_event_at_utc TEXT,
    updated_at        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key       TEXT NOT NULL UNIQUE,
    chat_id         INTEGER NOT NULL,
    text            TEXT NOT NULL,
    created_at_utc  TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    delivered_at_utc TEXT
);
"""


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def _parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Storage:
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None

    async def connect(self) -> None:
        self._db = await aiosqlite.connect(self._db_path)
        await self._db.execute("PRAGMA foreign_keys = ON")
        await self._db.executescript(SCHEMA)
        await self._db.commit()

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        assert self._db is not None, "Storage не подключён (вызовите connect())"
        return self._db

    # ---- Цели (F3) -------------------------------------------------------
    async def add_goal(self, chat_id: int, show_id: str, show_name: str, criterion: str = "any") -> int:
        cur = await self.db.execute(
            "INSERT INTO goals(chat_id, show_id, show_name, criterion, active, created_at) "
            "VALUES (?,?,?,?,1,?)",
            (chat_id, show_id, show_name, criterion, _iso(_now())),
        )
        await self.db.commit()
        return int(cur.lastrowid)

    async def list_goals(self, chat_id: int | None = None) -> list[Goal]:
        if chat_id is None:
            rows = await self.db.execute_fetchall("SELECT id, chat_id, show_id, show_name, criterion, active FROM goals")
        else:
            rows = await self.db.execute_fetchall(
                "SELECT id, chat_id, show_id, show_name, criterion, active FROM goals WHERE chat_id=?",
                (chat_id,),
            )
        return [
            Goal(id=r[0], chat_id=r[1], show_id=r[2], show_name=r[3], criterion=r[4], active=bool(r[5]))
            for r in rows
        ]

    async def get_goal_chat_id(self, goal_id: int) -> int | None:
        rows = await self.db.execute_fetchall("SELECT chat_id FROM goals WHERE id=?", (goal_id,))
        return int(rows[0][0]) if rows else None

    async def set_goal_active(self, goal_id: int, active: bool) -> None:
        await self.db.execute("UPDATE goals SET active=? WHERE id=?", (1 if active else 0, goal_id))
        await self.db.commit()

    async def delete_goal(self, goal_id: int) -> None:
        await self.db.execute("DELETE FROM goals WHERE id=?", (goal_id,))
        await self.db.commit()

    # ---- Наблюдения (F4) -------------------------------------------------
    async def add_watch(self, w: Watch) -> None:
        await self.db.execute(
            "INSERT OR REPLACE INTO watches(goal_id, show_id, event_id, begin_date_utc, t0_utc) "
            "VALUES (?,?,?,?,?)",
            (w.goal_id, w.show_id, w.event_id, _iso(w.begin_date_utc), _iso(w.t0_utc)),
        )
        await self.db.commit()

    async def list_active_watches(self) -> list[Watch]:
        rows = await self.db.execute_fetchall(
            "SELECT w.goal_id, w.show_id, w.event_id, w.begin_date_utc, w.t0_utc "
            "FROM watches w JOIN goals g ON g.id = w.goal_id WHERE g.active = 1"
        )
        return [
            Watch(goal_id=r[0], show_id=r[1], event_id=r[2], begin_date_utc=_parse(r[3]), t0_utc=_parse(r[4]))
            for r in rows
        ]

    # ---- Состояние детектора (§8 персистентность) ------------------------
    async def get_state(self, event_id: str) -> StoredState | None:
        rows = await self.db.execute_fetchall(
            "SELECT status, free_count, last_event_type, last_event_at_utc FROM state WHERE event_id=?",
            (event_id,),
        )
        if not rows:
            return None
        r = rows[0]
        return StoredState(
            status=ShowStatus(r[0]),
            free_count=r[1],
            last_event_type=EventType(r[2]) if r[2] else None,
            last_event_at_utc=_parse(r[3]),
        )

    async def save_state(self, event_id: str, show_id: str, st: StoredState) -> None:
        """Записывается на КАЖДОМ опросе, до генерации события (ТЗ §8)."""
        await self.db.execute(
            "INSERT INTO state(event_id, show_id, status, free_count, last_event_type, last_event_at_utc, updated_at) "
            "VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(event_id) DO UPDATE SET status=excluded.status, free_count=excluded.free_count, "
            "last_event_type=excluded.last_event_type, last_event_at_utc=excluded.last_event_at_utc, "
            "updated_at=excluded.updated_at",
            (
                event_id,
                show_id,
                st.status.value,
                st.free_count,
                st.last_event_type.value if st.last_event_type else None,
                _iso(st.last_event_at_utc),
                _iso(_now()),
            ),
        )
        await self.db.commit()

    # ---- Исходящая очередь (F7) ------------------------------------------
    async def enqueue(self, dedup_key: str, chat_id: int, text: str) -> bool:
        """Поставить уведомление в очередь. Дедуп по ключу: повтор игнорируется. True = поставлено."""
        cur = await self.db.execute(
            "INSERT OR IGNORE INTO outbox(dedup_key, chat_id, text, created_at_utc, attempts) "
            "VALUES (?,?,?,?,0)",
            (dedup_key, chat_id, text, _iso(_now())),
        )
        await self.db.commit()
        return cur.rowcount > 0

    async def pending_outbox(self) -> list[OutboxItem]:
        rows = await self.db.execute_fetchall(
            "SELECT id, dedup_key, chat_id, text, created_at_utc, attempts, delivered_at_utc "
            "FROM outbox WHERE delivered_at_utc IS NULL ORDER BY id"
        )
        return [
            OutboxItem(
                id=r[0], dedup_key=r[1], chat_id=r[2], text=r[3],
                created_at_utc=_parse(r[4]), attempts=r[5], delivered_at_utc=_parse(r[6]),
            )
            for r in rows
        ]

    async def mark_delivered(self, item_id: int) -> None:
        await self.db.execute("UPDATE outbox SET delivered_at_utc=? WHERE id=?", (_iso(_now()), item_id))
        await self.db.commit()

    async def bump_attempts(self, item_id: int) -> None:
        await self.db.execute("UPDATE outbox SET attempts = attempts + 1 WHERE id=?", (item_id,))
        await self.db.commit()
