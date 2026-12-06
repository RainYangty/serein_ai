"""SQLite-backed, permission-gated group history.

Design notes
------------
* Nothing is persisted for a group until a group owner/admin runs the
  authorization command.  This is the app-level "管理员放权" switch.
* Only the newest ``history_limit`` messages (default 100) per group are kept.
* A TTL removes stale rows even when a group is inactive.
* All timestamps are Unix seconds (UTC), formatting happens at the edge.
"""

from __future__ import annotations

import random
import time
import uuid
from pathlib import Path

import aiosqlite

from .models import GroupState, SessionState, StoredMedia, StoredMessage
from .utils import contains_sensitive, get_logger

log = get_logger("history")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS groups (
    group_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    history_enabled INTEGER NOT NULL DEFAULT 0,
    topic_enabled INTEGER NOT NULL DEFAULT 1,
    random_enabled INTEGER NOT NULL DEFAULT 1,
    active_enabled INTEGER NOT NULL DEFAULT 1,
    granted_by TEXT,
    granted_at REAL,
    full_mode_seen INTEGER NOT NULL DEFAULT 0,
    last_bot_at REAL,
    last_message_at REAL,
    next_random_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    session_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    group_id TEXT NOT NULL,
    started_at REAL NOT NULL,
    last_active_at REAL NOT NULL,
    message_count INTEGER NOT NULL DEFAULT 0,
    user_count INTEGER NOT NULL DEFAULT 0,
    title TEXT,
    summary TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_group_active
    ON sessions(group_id, last_active_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_platform_active
    ON sessions(platform, last_active_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    message_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    nickname TEXT NOT NULL,
    content TEXT NOT NULL,
    ts REAL NOT NULL,
    is_bot INTEGER NOT NULL DEFAULT 0,
    role TEXT NOT NULL DEFAULT 'member',
    quoted_at REAL,
    session_id TEXT,
    UNIQUE(group_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_messages_group_ts ON messages(group_id, ts DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_messages_group_user ON messages(group_id, user_id);

CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    message_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    nickname TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'image',
    content_type TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    ts REAL NOT NULL,
    expires_at REAL NOT NULL,
    quoted_at REAL,
    UNIQUE(group_id, message_id, path)
);
CREATE INDEX IF NOT EXISTS idx_media_group_ts ON media(group_id, ts DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_media_expires ON media(expires_at);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    ts REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_group_ts ON audit_log(group_id, ts DESC);
"""

GROUP_COLUMNS = {
    "history_enabled",
    "topic_enabled",
    "random_enabled",
    "active_enabled",
    "granted_by",
    "granted_at",
    "full_mode_seen",
    "last_bot_at",
    "last_message_at",
    "next_random_at",
}


def _row_to_group(row: aiosqlite.Row, message_count: int = 0) -> GroupState:
    return GroupState(
        group_id=row["group_id"],
        platform=row["platform"],
        history_enabled=bool(row["history_enabled"]),
        topic_enabled=bool(row["topic_enabled"]),
        random_enabled=bool(row["random_enabled"]),
        active_enabled=bool(row["active_enabled"]),
        granted_by=row["granted_by"],
        granted_at=row["granted_at"],
        full_mode_seen=bool(row["full_mode_seen"]),
        last_bot_at=row["last_bot_at"],
        last_message_at=row["last_message_at"],
        next_random_at=row["next_random_at"],
        message_count=message_count,
    )


def _row_to_session(row: aiosqlite.Row) -> SessionState:
    return SessionState(
        session_id=row["session_id"],
        platform=row["platform"],
        group_id=row["group_id"],
        started_at=row["started_at"],
        last_active_at=row["last_active_at"],
        message_count=int(row["message_count"] or 0),
        user_count=int(row["user_count"] or 0),
        title=row["title"] or "",
        summary=row["summary"] or "",
    )


def _row_to_message(row: aiosqlite.Row) -> StoredMessage:
    return StoredMessage(
        id=row["id"],
        group_id=row["group_id"],
        message_id=row["message_id"],
        user_id=row["user_id"],
        nickname=row["nickname"],
        content=row["content"],
        timestamp=row["ts"],
        is_bot=bool(row["is_bot"]),
        role=row["role"],
        quoted_at=row["quoted_at"],
        session_id=row["session_id"] if "session_id" in row.keys() else None,
    )


def _row_to_media(row: aiosqlite.Row) -> StoredMedia:
    return StoredMedia(
        id=int(row["id"]),
        group_id=row["group_id"],
        platform=row["platform"],
        message_id=row["message_id"],
        user_id=row["user_id"],
        nickname=row["nickname"],
        kind=row["kind"],
        content_type=row["content_type"],
        filename=row["filename"],
        path=row["path"],
        timestamp=float(row["ts"]),
        expires_at=float(row["expires_at"]),
        quoted_at=row["quoted_at"],
    )


class HistoryStore:
    def __init__(
        self,
        path: str | Path,
        limit: int = 100,
        ttl_days: int = 7,
        session_idle_minutes: int = 30,
        media_ttl_days: int = 7,
    ) -> None:
        self.path = Path(path)
        self.limit = max(1, int(limit))
        self.ttl_seconds = max(1, int(ttl_days)) * 86400
        self.session_idle_minutes = max(1, int(session_idle_minutes))
        self.media_ttl_seconds = max(1, int(media_ttl_days)) * 86400
        self._db: aiosqlite.Connection | None = None

    async def open(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(str(self.path))
        self._db.row_factory = aiosqlite.Row
        await self._db.executescript(SCHEMA)
        # Migration for databases created before session records existed.
        columns = {
            row["name"]
            for row in await (await self._db.execute("PRAGMA table_info(messages)")).fetchall()
        }
        if "session_id" not in columns:
            await self._db.execute("ALTER TABLE messages ADD COLUMN session_id TEXT")
        await self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, ts ASC)"
        )
        await self._db.commit()
        await self.cleanup_expired()

    async def close(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    @property
    def db(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("HistoryStore.open() must be called first")
        return self._db

    # ------------------------------------------------------------------ groups
    async def ensure_group(self, group_id: str, platform: str) -> GroupState:
        now = time.time()
        await self.db.execute(
            """
            INSERT INTO groups (group_id, platform, created_at, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(group_id) DO UPDATE SET platform=excluded.platform,
                                                updated_at=excluded.updated_at
            """,
            (group_id, platform, now, now),
        )
        await self.db.commit()
        group = await self.get_group(group_id)
        assert group is not None
        return group

    async def get_group(self, group_id: str) -> GroupState | None:
        row = await (
            await self.db.execute("SELECT * FROM groups WHERE group_id = ?", (group_id,))
        ).fetchone()
        if row is None:
            return None
        count = await self.count_messages(group_id)
        return _row_to_group(row, count)

    async def list_groups(self) -> list[GroupState]:
        rows = await (
            await self.db.execute("SELECT * FROM groups ORDER BY updated_at DESC")
        ).fetchall()
        groups: list[GroupState] = []
        for row in rows:
            groups.append(_row_to_group(row, await self.count_messages(row["group_id"])))
        return groups

    async def update_group(self, group_id: str, **fields: object) -> None:
        invalid = set(fields) - GROUP_COLUMNS
        if invalid:
            raise ValueError(f"invalid group fields: {sorted(invalid)}")
        if not fields:
            return
        fields["updated_at"] = time.time()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [group_id]
        await self.db.execute(f"UPDATE groups SET {assignments} WHERE group_id = ?", values)
        await self.db.commit()

    async def set_permission(
        self,
        group_id: str,
        enabled: bool,
        actor_id: str,
        platform: str = "qq_official",
    ) -> GroupState:
        now = time.time()
        await self.ensure_group(group_id, platform)
        if enabled:
            await self.db.execute(
                """
                UPDATE groups
                SET history_enabled = 1, granted_by = ?, granted_at = ?, updated_at = ?,
                    next_random_at = CASE
                        WHEN next_random_at IS NULL OR next_random_at < ? THEN ? ELSE next_random_at END
                WHERE group_id = ?
                """,
                (actor_id, now, now, now, now + 300, group_id),
            )
            await self.audit(group_id, actor_id, "grant_history", "enabled")
        else:
            await self.db.execute(
                "UPDATE groups SET history_enabled = 0, updated_at = ? WHERE group_id = ?",
                (now, group_id),
            )
            await self.audit(group_id, actor_id, "revoke_history", "disabled")
        await self.db.commit()
        group = await self.get_group(group_id)
        assert group is not None
        return group

    async def mark_full_mode(self, group_id: str, platform: str) -> None:
        await self.ensure_group(group_id, platform)
        await self.db.execute(
            "UPDATE groups SET full_mode_seen = 1, updated_at = ? WHERE group_id = ?",
            (time.time(), group_id),
        )
        await self.db.commit()

    async def touch_bot(self, group_id: str) -> None:
        now = time.time()
        await self.db.execute(
            "UPDATE groups SET last_bot_at = ?, updated_at = ? WHERE group_id = ?",
            (now, now, group_id),
        )
        await self.db.commit()

    async def schedule_next_random(self, group_id: str, next_at: float) -> None:
        await self.db.execute(
            "UPDATE groups SET next_random_at = ?, updated_at = ? WHERE group_id = ?",
            (next_at, time.time(), group_id),
        )
        await self.db.commit()

    async def purge_group(self, group_id: str, actor_id: str = "system") -> int:
        cursor = await self.db.execute("DELETE FROM messages WHERE group_id = ?", (group_id,))
        await self.db.execute("DELETE FROM sessions WHERE group_id = ?", (group_id,))
        await self.db.commit()
        await self.audit(group_id, actor_id, "purge_history", f"deleted={cursor.rowcount}")
        return max(0, cursor.rowcount)

    # ----------------------------------------------------------------- sessions
    async def ensure_session(
        self,
        group_id: str,
        platform: str,
        now: float | None = None,
        idle_minutes: int = 30,
    ) -> str:
        """Return the active session for a group, creating one after idle."""
        now = now or time.time()
        row = await (
            await self.db.execute(
                """
            SELECT * FROM sessions
            WHERE group_id = ? AND platform = ?
            ORDER BY last_active_at DESC LIMIT 1
            """,
                (group_id, platform),
            )
        ).fetchone()
        if row is not None and now - float(row["last_active_at"]) <= idle_minutes * 60:
            await self.db.execute(
                "UPDATE sessions SET last_active_at = ? WHERE session_id = ?",
                (now, row["session_id"]),
            )
            await self.db.commit()
            return str(row["session_id"])
        session_id = f"{platform}:{group_id}:{uuid.uuid4().hex[:12]}"
        await self.db.execute(
            """
            INSERT INTO sessions
                (session_id, platform, group_id, started_at, last_active_at,
                 message_count, user_count, title, summary)
            VALUES (?, ?, ?, ?, ?, 0, 0, NULL, NULL)
            """,
            (session_id, platform, group_id, now, now),
        )
        await self.db.commit()
        return session_id

    async def new_session(self, group_id: str, platform: str) -> str:
        """Force a fresh conversation session; old messages stay in the DB."""
        now = time.time()
        session_id = f"{platform}:{group_id}:{uuid.uuid4().hex[:12]}"
        await self.db.execute(
            """
            INSERT INTO sessions
                (session_id, platform, group_id, started_at, last_active_at,
                 message_count, user_count, title, summary)
            VALUES (?, ?, ?, ?, ?, 0, 0, NULL, NULL)
            """,
            (session_id, platform, group_id, now, now),
        )
        await self.db.commit()
        return session_id

    async def touch_session(
        self,
        session_id: str,
        user_id: str,
        content: str,
        is_bot: bool = False,
        now: float | None = None,
    ) -> None:
        now = now or time.time()
        title = None
        if not is_bot and content.strip():
            title = " ".join(content.split())[:40]
        await self.db.execute(
            """
            UPDATE sessions
            SET last_active_at = ?,
                message_count = (SELECT COUNT(*) FROM messages WHERE session_id = ?),
                user_count = (
                    SELECT COUNT(DISTINCT user_id) FROM messages
                    WHERE session_id = ? AND is_bot = 0
                ),
                title = COALESCE(title, ?)
            WHERE session_id = ?
            """,
            (now, session_id, session_id, title, session_id),
        )

    async def latest_session(
        self, group_id: str, platform: str | None = None
    ) -> SessionState | None:
        if platform:
            row = await (
                await self.db.execute(
                    """
                SELECT * FROM sessions
                WHERE group_id = ? AND platform = ?
                ORDER BY last_active_at DESC LIMIT 1
                """,
                    (group_id, platform),
                )
            ).fetchone()
        else:
            row = await (
                await self.db.execute(
                    """
                SELECT * FROM sessions WHERE group_id = ?
                ORDER BY last_active_at DESC LIMIT 1
                """,
                    (group_id,),
                )
            ).fetchone()
        return _row_to_session(row) if row else None

    async def get_session(self, session_id: str) -> SessionState | None:
        row = await (
            await self.db.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,))
        ).fetchone()
        return _row_to_session(row) if row else None

    async def list_sessions(
        self, group_id: str | None = None, limit: int = 20
    ) -> list[SessionState]:
        limit = max(1, min(int(limit), 200))
        if group_id:
            rows = await (
                await self.db.execute(
                    """
                SELECT * FROM sessions WHERE group_id = ?
                ORDER BY last_active_at DESC LIMIT ?
                """,
                    (group_id, limit),
                )
            ).fetchall()
        else:
            rows = await (
                await self.db.execute(
                    "SELECT * FROM sessions ORDER BY last_active_at DESC LIMIT ?",
                    (limit,),
                )
            ).fetchall()
        return [_row_to_session(row) for row in rows]

    async def session_messages(self, session_id: str, limit: int = 200) -> list[StoredMessage]:
        rows = await (
            await self.db.execute(
                """
            SELECT * FROM messages WHERE session_id = ?
            ORDER BY ts ASC, id ASC LIMIT ?
            """,
                (session_id, max(1, min(int(limit), 500))),
            )
        ).fetchall()
        return [_row_to_message(row) for row in rows]

    # ---------------------------------------------------------------- messages
    async def add_message(
        self,
        group_id: str,
        platform: str,
        message_id: str,
        user_id: str,
        nickname: str,
        content: str,
        timestamp: float,
        is_bot: bool = False,
        role: str = "member",
        session_id: str | None = None,
        force: bool = False,
    ) -> bool:
        """Persist a message iff the group has authorized history reading.

        ``force=True`` is used by pure-chat mode, where reading history is the
        product itself and there is no authorization command.
        """
        group = await self.get_group(group_id)
        if group is None or (not force and not group.history_enabled):
            return False
        if session_id is None:
            session_id = await self.ensure_session(
                group_id, platform, timestamp, self.session_idle_minutes
            )
        cursor = await self.db.execute(
            """
            INSERT OR IGNORE INTO messages
                (group_id, platform, message_id, user_id, nickname, content, ts,
                 is_bot, role, session_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                group_id,
                platform,
                message_id,
                user_id,
                nickname[:80],
                content[:2000],
                timestamp,
                int(is_bot),
                role,
                session_id,
            ),
        )
        inserted = cursor.rowcount > 0
        if inserted:
            await self.touch_session(session_id, user_id, content, is_bot, timestamp)
            await self.db.execute(
                """
                DELETE FROM messages
                WHERE group_id = ?
                  AND id NOT IN (
                      SELECT id FROM messages WHERE group_id = ?
                      ORDER BY ts DESC, id DESC LIMIT ?
                  )
                """,
                (group_id, group_id, self.limit),
            )
            await self.db.execute(
                "UPDATE groups SET last_message_at = ?, updated_at = ? WHERE group_id = ?",
                (timestamp, time.time(), group_id),
            )
        await self.db.commit()
        return inserted

    async def count_messages(self, group_id: str) -> int:
        row = await (
            await self.db.execute(
                "SELECT COUNT(*) AS n FROM messages WHERE group_id = ?", (group_id,)
            )
        ).fetchone()
        return int(row["n"]) if row else 0

    async def recent_messages(
        self,
        group_id: str,
        limit: int | None = None,
        include_bot: bool = True,
    ) -> list[StoredMessage]:
        limit = self.limit if limit is None else max(0, int(limit))
        clause = "" if include_bot else "AND is_bot = 0"
        rows = await (
            await self.db.execute(
                f"""
            SELECT * FROM (
                SELECT * FROM messages
                WHERE group_id = ? {clause}
                ORDER BY ts DESC, id DESC LIMIT ?
            ) ORDER BY ts ASC, id ASC
            """,
                (group_id, limit),
            )
        ).fetchall()
        return [_row_to_message(row) for row in rows]

    async def get_message(self, group_id: str, message_id: str) -> StoredMessage | None:
        row = await (
            await self.db.execute(
                "SELECT * FROM messages WHERE group_id = ? AND message_id = ?",
                (group_id, message_id),
            )
        ).fetchone()
        return _row_to_message(row) if row else None

    async def random_candidate(
        self,
        group_id: str,
        min_age_seconds: int = 600,
        max_age_seconds: int | None = None,
        cooldown_seconds: int = 86400,
        rng: random.Random | None = None,
    ) -> StoredMessage | None:
        """Pick a safe, not-recently-quoted historical message."""
        now = time.time()
        newest = now - max(0, min_age_seconds)
        oldest = now - (max_age_seconds or self.ttl_seconds)
        quoted_before = now - max(0, cooldown_seconds)
        rows = await (
            await self.db.execute(
                """
            SELECT * FROM messages
            WHERE group_id = ?
              AND is_bot = 0
              AND ts BETWEEN ? AND ?
              AND length(content) BETWEEN 4 AND 240
              AND content NOT LIKE '/%'
              AND content NOT IN ('[图片]', '[表情]', '[语音]', '[视频]', '[文件]')
              AND (quoted_at IS NULL OR quoted_at < ?)
            ORDER BY RANDOM()
            LIMIT 40
            """,
                (group_id, oldest, newest, quoted_before),
            )
        ).fetchall()
        candidates: list[StoredMessage] = []
        for row in rows:
            msg = _row_to_message(row)
            if contains_sensitive(msg.content):
                continue
            if "http://" in msg.content or "https://" in msg.content:
                continue
            if msg.quoted_at is not None and msg.quoted_at > quoted_before:
                continue
            candidates.append(msg)
        if not candidates:
            return None
        # Prefer slightly longer, more conversational messages.
        weights = [1.0 + min(len(m.content), 80) / 80 for m in candidates]
        chooser = rng or random
        return chooser.choices(candidates, weights=weights, k=1)[0]

    async def mark_quoted(self, group_id: str, message_id: str) -> None:
        await self.db.execute(
            "UPDATE messages SET quoted_at = ? WHERE group_id = ? AND message_id = ?",
            (time.time(), group_id, message_id),
        )
        await self.db.commit()

    # ------------------------------------------------------------------- audit
    async def audit(self, group_id: str, actor_id: str, action: str, detail: str = "") -> None:
        await self.db.execute(
            "INSERT INTO audit_log (group_id, actor_id, action, detail, ts) VALUES (?, ?, ?, ?, ?)",
            (group_id, actor_id, action, detail[:500], time.time()),
        )
        await self.db.commit()

    async def add_media(
        self,
        group_id: str,
        platform: str,
        message_id: str,
        user_id: str,
        nickname: str,
        path: str,
        content_type: str = "",
        filename: str = "",
        kind: str = "image",
        timestamp: float | None = None,
    ) -> bool:
        ts = timestamp or time.time()
        cursor = await self.db.execute(
            """
            INSERT OR IGNORE INTO media
                (group_id, platform, message_id, user_id, nickname, kind,
                 content_type, filename, path, ts, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                group_id,
                platform,
                message_id,
                user_id,
                nickname[:80],
                kind,
                content_type[:80],
                filename[:160],
                path,
                ts,
                ts + self.media_ttl_seconds,
            ),
        )
        await self.db.commit()
        return cursor.rowcount > 0

    async def random_media_candidate(
        self,
        group_id: str,
        min_age_seconds: int = 600,
        cooldown_seconds: int = 6 * 3600,
        rng: random.Random | None = None,
    ) -> StoredMedia | None:
        now = time.time()
        newest = now - max(0, min_age_seconds)
        quoted_before = now - max(0, cooldown_seconds)
        rows = await (
            await self.db.execute(
                """
                SELECT * FROM media
                WHERE group_id = ?
                  AND ts <= ?
                  AND expires_at > ?
                  AND (quoted_at IS NULL OR quoted_at < ?)
                ORDER BY RANDOM()
                LIMIT 40
                """,
                (group_id, newest, now, quoted_before),
            )
        ).fetchall()
        if not rows:
            return None
        candidates = [_row_to_media(row) for row in rows]
        weights = [1.0 for _ in candidates]
        chooser = rng or random
        return chooser.choices(candidates, weights=weights, k=1)[0]

    async def replay_counts(self, group_id: str) -> tuple[int, int]:
        """Count stored user text/media by type, regardless of quote cooldown.

        Type selection uses this ratio (e.g. 36 text + 1 image = 1/37 image),
        while the actual candidate query still applies age/cooldown filters.
        """
        now = time.time()
        cutoff = now - self.ttl_seconds
        text_row = await (
            await self.db.execute(
                """
                SELECT COUNT(*) AS n FROM messages
                WHERE group_id = ?
                  AND is_bot = 0
                  AND ts >= ?
                  AND length(content) BETWEEN 4 AND 240
                  AND content NOT LIKE '/%'
                  AND content NOT IN ('[图片]', '[表情]', '[语音]', '[视频]', '[文件]')
                """,
                (group_id, cutoff),
            )
        ).fetchone()
        media_row = await (
            await self.db.execute(
                """
                SELECT COUNT(*) AS n FROM media
                WHERE group_id = ?
                  AND expires_at > ?
                """,
                (group_id, now),
            )
        ).fetchone()
        return int(text_row["n"] if text_row else 0), int(media_row["n"] if media_row else 0)

    async def list_media(self, group_id: str, limit: int = 100) -> list[StoredMedia]:
        rows = await (
            await self.db.execute(
                """
                SELECT * FROM media
                WHERE group_id = ?
                ORDER BY ts DESC, id DESC LIMIT ?
                """,
                (group_id, max(1, min(int(limit), 200))),
            )
        ).fetchall()
        return [_row_to_media(row) for row in rows]

    async def get_media(self, media_id: int) -> StoredMedia | None:
        row = await (
            await self.db.execute("SELECT * FROM media WHERE id = ?", (int(media_id),))
        ).fetchone()
        return _row_to_media(row) if row else None

    async def mark_media_quoted(self, group_id: str, media_id: int) -> None:
        await self.db.execute(
            "UPDATE media SET quoted_at = ? WHERE group_id = ? AND id = ?",
            (time.time(), group_id, media_id),
        )
        await self.db.commit()

    async def cleanup_expired_media(self) -> list[str]:
        now = time.time()
        rows = await (
            await self.db.execute("SELECT path FROM media WHERE expires_at <= ?", (now,))
        ).fetchall()
        paths = [str(row["path"]) for row in rows]
        await self.db.execute("DELETE FROM media WHERE expires_at <= ?", (now,))
        await self.db.commit()
        return paths

    async def purge_media(self, group_id: str) -> list[str]:
        rows = await (
            await self.db.execute("SELECT path FROM media WHERE group_id = ?", (group_id,))
        ).fetchall()
        paths = [str(row["path"]) for row in rows]
        await self.db.execute("DELETE FROM media WHERE group_id = ?", (group_id,))
        await self.db.commit()
        return paths

    async def cleanup_expired(self) -> int:
        cutoff = time.time() - self.ttl_seconds
        cursor = await self.db.execute("DELETE FROM messages WHERE ts < ?", (cutoff,))
        await self.db.execute("DELETE FROM sessions WHERE last_active_at < ?", (cutoff,))
        await self.db.commit()
        return max(0, cursor.rowcount)
