# pylint: disable=logging-fstring-interpolation  # upstream AI-Connect style, kept to minimise the fork's diff
"""SQLite message store of the Bridge: history and offline delivery."""

import json
import logging
import os
import sqlite3
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite

from bridge_time import bridge_timestamp
from config_loader import MAX_FRAME_DEPTH, scrub_surrogates, too_deep

from .roles import SenderGroup

logger = logging.getLogger(__name__)

StoredCallback = Callable[[dict], Awaitable[None]]
DEFAULT_DB_PATH = "~/.config/ai-connect/messages.db"

_COLUMNS = "id, from_peer, to_peer, content, context, timestamp"
# Timestamps have millisecond resolution and tie within a burst, so every
# ordering by timestamp breaks ties by rowid, the order of storing


def create_owner_only(path: Path) -> None:
    """Create the database file readable by its owner only, and tighten an old one.

    On Windows chmod only sets the read-only flag; there the file keeps the
    ACL of its directory (the user profile), which is the best effort.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    try:
        os.chmod(path, 0o600)
    except OSError as error:
        logger.warning(f"Could not restrict {path} to its owner: {error}")


def _context(text: str | None):
    # A row from before frames had a depth limit: scrubbing it would recurse, so deeper than a frame may be is dropped
    try:
        context = json.loads(text) if text else None
    except (ValueError, RecursionError):
        return None
    return None if too_deep(context, MAX_FRAME_DEPTH) else context


def _row_to_message(row: sqlite3.Row) -> dict:
    # Cleaned on the way out too: rows stored before 0.4.0 hold what their sender sent
    return scrub_surrogates({
        "id": row[0],
        "from": row[1],
        "to": row[2],
        "content": row[3],
        "context": _context(row[4]),
        "timestamp": row[5]
    })


def _from_group(group: SenderGroup) -> tuple[str, list[str]]:
    """The WHERE condition, and its parameters, for the messages of a sender group.

    A root's sessions are the range ["<root>:", "<root>;"), ';' being the
    character after ':': no LIKE (a name may hold % or _), and idx_from_peer
    serves it.

    The excluded roots are every enrolled name, so they go as one JSON
    parameter: an OR per name passes SQLite's expression depth of 1000 near
    500 names. Their rows are looked up once from the list (NOT IN), not the
    list once per message; ensure_ascii=False, so SQLite reads every name as
    written.
    """
    clauses, params = [], []
    if group.roots is not None:
        # One name (roles.sender_group), and as written here idx_from_peer finds its messages
        clause = " OR ".join("from_peer = ? OR (from_peer >= ? AND from_peer < ?)" for _ in group.roots)
        clauses.append(f"({clause})")
        params += [value for root in group.roots for value in (root, root + ":", root + ";")]
    if group.excluded:
        # CROSS JOIN keeps the names outermost: each is two seeks of idx_from_peer
        clauses.append("from_peer NOT IN ("
                       "SELECT m.from_peer FROM json_each(?) AS root CROSS JOIN messages AS m "
                       "ON m.from_peer = root.value "
                       "UNION ALL SELECT m.from_peer FROM json_each(?) AS root CROSS JOIN messages AS m "
                       "ON m.from_peer >= root.value || ':' AND m.from_peer < root.value || ';')")
        params += [json.dumps(group.excluded, ensure_ascii=False)] * 2
    return " AND ".join(clauses) or "1", params


class MessageStore:
    """Stores every message; direct messages to offline peers wait here."""

    def __init__(self, db_path: str | None = None, max_stored_per_peer: int = 0):
        self.db_path = Path(db_path or DEFAULT_DB_PATH).expanduser()
        # Per sender; beyond it the sender's oldest messages go. 0 = no cap
        self.max_stored_per_peer = max_stored_per_peer
        self._db: aiosqlite.Connection | None = None
        self._on_stored: StoredCallback | None = None

    def on_stored(self, callback: StoredCallback) -> None:
        """Call back with every message once it is stored (the observers' feed)."""
        self._on_stored = callback

    async def connect(self) -> None:
        """Open the database and create the table."""
        create_owner_only(self.db_path)
        self._db = await aiosqlite.connect(self.db_path)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                from_peer TEXT NOT NULL,
                to_peer TEXT NOT NULL,
                content TEXT NOT NULL,
                context TEXT,
                timestamp TEXT NOT NULL,
                delivered INTEGER DEFAULT 0
            )
        """)
        await self._db.execute("""
            CREATE INDEX IF NOT EXISTS idx_to_peer ON messages(to_peer, delivered)
        """)
        await self._db.execute("CREATE INDEX IF NOT EXISTS idx_from_peer ON messages(from_peer)")
        # Since when each restricted name has had the token it has now (cut_offs)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS restricted_peers (
                name TEXT PRIMARY KEY,
                token_sha256 TEXT NOT NULL,
                since TEXT NOT NULL
            )
        """)
        await self._db.commit()

    @property
    def _conn(self) -> aiosqlite.Connection:
        if self._db is None:
            raise RuntimeError("MessageStore not connected, call connect() first")
        return self._db

    async def close(self) -> None:
        """Close the database."""
        if self._db:
            await self._db.close()
            self._db = None

    async def cut_offs(self, peers: dict[str, str]) -> dict[str, str]:
        """name -> the time from which a restricted peer may read what is stored under its name.

        Set when the Bridge first sees the name restricted with this token, and again when the token changes:
        a reused name does not inherit its earlier holder's history or waiting messages.
        """
        since = {}
        now = bridge_timestamp(datetime.now(timezone.utc))
        for name, digest in peers.items():
            await self._conn.execute(
                "INSERT INTO restricted_peers (name, token_sha256, since) VALUES (?, ?, ?) ON CONFLICT(name) DO "
                "UPDATE SET token_sha256 = excluded.token_sha256, since = excluded.since "
                "WHERE token_sha256 != excluded.token_sha256",
                (name, digest, now),
            )
            rows = await self._conn.execute_fetchall("SELECT since FROM restricted_peers WHERE name = ?", (name,))
            since[name] = rows[0][0]
        await self._conn.commit()
        return since

    async def store(
        self,
        from_peer: str,
        to_peer: str,
        content: str,
        context: dict | None,
        delivered: bool,
        group: SenderGroup | None = None,
        max_stored_per_group: int = 0,
        msg_id: str | None = None,
    ) -> dict:
        """Store a message and return it as sent to peers.

        group, max_stored_per_group: the cap over every sender name of one
        token, beside the per-name one. 0 = no cap. msg_id: the caller's, when
        it must know the id before the row can be read.
        """
        msg_id = msg_id or str(uuid.uuid4())
        timestamp = bridge_timestamp(datetime.now(timezone.utc))
        context_json = json.dumps(context) if context else None

        await self._conn.execute(
            """
            INSERT INTO messages (id, from_peer, to_peer, content, context, timestamp, delivered)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (msg_id, from_peer, to_peer, content, context_json, timestamp, int(delivered))
        )
        await self._enforce_cap(from_peer)
        if group is not None and max_stored_per_group:
            await self._enforce_group_cap(from_peer, group, max_stored_per_group)
        await self._conn.commit()
        message = {
            "id": msg_id,
            "from": from_peer,
            "to": to_peer,
            "content": content,
            "context": context,
            "timestamp": timestamp
        }
        if self._on_stored:
            await self._on_stored(message)
        return message

    async def _enforce_cap(self, from_peer: str) -> None:
        """Delete the sender's oldest messages beyond max_stored_per_peer."""
        if not self.max_stored_per_peer:
            return
        cursor = await self._conn.execute(
            """
            DELETE FROM messages WHERE from_peer = ? AND rowid NOT IN (
                SELECT rowid FROM messages WHERE from_peer = ? ORDER BY rowid DESC LIMIT ?
            )
            """,
            (from_peer, from_peer, self.max_stored_per_peer)
        )
        if cursor.rowcount > 0:
            logger.warning(json.dumps({
                "event": "store_cap", "peer": from_peer, "deleted": cursor.rowcount,
                "cap": self.max_stored_per_peer,
            }))

    async def _enforce_group_cap(self, from_peer: str, group: SenderGroup, cap: int) -> None:
        """Delete the group's oldest messages beyond cap."""
        where, params = _from_group(group)
        # One statement: with an await between counting and deleting, two senders
        # would each delete the excess. MAX(0, ...): a negative LIMIT is no limit
        cursor = await self._conn.execute(
            f"DELETE FROM messages WHERE rowid IN (SELECT rowid FROM messages WHERE {where} ORDER BY rowid "
            f"LIMIT MAX(0, (SELECT COUNT(*) FROM messages WHERE {where}) - ?))",
            (*params, *params, cap),
        )
        if cursor.rowcount > 0:
            logger.warning(json.dumps({"event": "store_cap_token", "peer": from_peer, "deleted": cursor.rowcount,
                                       "cap": cap}))

    async def get_unread(self, peer: str, machine: str | None = None) -> list[dict]:
        """Direct messages to this peer that have not been delivered yet.

        machine: the enrolled name peer is a session of; what waits for it counts too.
        """
        # execute_fetchall: one step of the database thread, so no send can mark
        # a row and end between the read and its rows arriving
        rows = await self._conn.execute_fetchall(
            f"""
            SELECT {_COLUMNS}
            FROM messages
            WHERE to_peer IN (?, ?) AND delivered = 0
            ORDER BY timestamp ASC, rowid ASC
            """,
            (peer, machine or peer)
        )
        return [_row_to_message(row) for row in rows]

    async def unread_size(self, peer: str, group: SenderGroup | None = None) -> tuple[int, int]:
        """How many direct messages wait for this peer, and their content and context bytes.

        group: only those from its senders.
        """
        where, params = _from_group(group) if group else ("1", [])
        cursor = await self._conn.execute(
            f"""
            SELECT COUNT(*),
                   COALESCE(SUM(LENGTH(CAST(content AS BLOB)) + COALESCE(LENGTH(CAST(context AS BLOB)), 0)), 0)
            FROM messages
            WHERE to_peer = ? AND delivered = 0 AND {where}
            """,
            (peer, *params)
        )
        count, size = await cursor.fetchone()
        return count, size

    async def mark_delivered(self, message_ids: list[str]) -> None:
        """Mark messages as delivered."""
        if not message_ids:
            return
        placeholders = ",".join("?" * len(message_ids))
        await self._conn.execute(
            f"UPDATE messages SET delivered = 1 WHERE id IN ({placeholders})",
            message_ids
        )
        await self._conn.commit()

    async def delete_older_than(self, days: int) -> int:
        """Delete messages older than days; return how many."""
        # Compare the date only: older rows use "YYYY-MM-DD HH:MM:SS",
        # newer ones ISO with "T" and "Z"
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
        cursor = await self._conn.execute(
            "DELETE FROM messages WHERE substr(timestamp, 1, 10) < ?", (cutoff,)
        )
        await self._conn.commit()
        return cursor.rowcount

    async def latest_to_since(
        self, peer: str, since: str, machine: str | None = None, visible: Callable[[dict], bool] = lambda _message: True,
    ) -> dict | None:
        """The newest message to peer (or to everyone, from someone else) after since.

        machine: the enrolled name peer is a session of; what was sent to it counts too.

        visible: whether peer may see a message; the newest one it may is returned.
        """
        cursor = await self._conn.execute(
            f"""
            SELECT {_COLUMNS}
            FROM messages
            WHERE (to_peer IN (?, ?) OR (to_peer = '*' AND from_peer != ?)) AND timestamp > ?
            ORDER BY timestamp DESC, rowid DESC
            """,
            (peer, machine or peer, peer, since)
        )
        async for row in cursor:
            message = _row_to_message(row)
            if visible(message):
                await cursor.close()
                return message
        return None

    async def get_history(
        self,
        peer1: str,
        peer2: str,
        limit: int = 50,
        machine: str | None = None,
        with_sessions: bool = False,
    ) -> list[dict]:
        """The latest messages between two peers, oldest first.

        machine: the enrolled name peer1 is a session of; what peer2 sent to
        it counts as sent to peer1. with_sessions: peer2 is an enrolled name,
        and stands for each of its sessions ("<peer2>:<label>") as well.
        """
        # Compared with substr, not LIKE: a name may hold % or _
        prefix = peer2 + ":" if with_sessions else None
        is_peer2 = "({0} = ? OR (? IS NOT NULL AND substr({0}, 1, length(?)) = ?))"
        peer2_args = (peer2, prefix, prefix, prefix)
        cursor = await self._conn.execute(
            f"""
            SELECT * FROM (
                SELECT {_COLUMNS}, rowid AS seq
                FROM messages
                WHERE (from_peer = ? AND {is_peer2.format("to_peer")})
                   OR ({is_peer2.format("from_peer")} AND to_peer IN (?, ?))
                ORDER BY timestamp DESC, seq DESC
                LIMIT ?
            )
            ORDER BY timestamp, seq
            """,
            (peer1, *peer2_args, *peer2_args, peer1, machine or peer1, limit)
        )
        return [_row_to_message(row) for row in await cursor.fetchall()]

    async def history_all(
        self, since: str, before: str | None, limit: int, before_id: str | None = None,
    ) -> list[dict]:
        """The latest messages between any peers after since, oldest first.

        To page further back, pass the timestamp and id of the oldest message of
        the previous page as before and before_id: the page holds what is stored
        ahead of that message, those sharing its millisecond included.

        before alone is exclusive, so it skips the rest of a millisecond that a
        page boundary splits. When the message of before_id has been deleted,
        before is inclusive instead: messages may repeat, none is skipped.
        Raises LookupError when it has been deleted and there is no before.
        """
        older, params = "? IS NULL OR timestamp < ?", (before, before)
        if before_id is not None:
            rows = await self._conn.execute_fetchall(
                "SELECT timestamp, rowid FROM messages WHERE id = ?", (before_id,)
            )
            if rows:
                timestamp, seq = rows[0]
                older, params = "timestamp < ? OR (timestamp = ? AND rowid < ?)", (timestamp, timestamp, seq)
            elif before is None:
                raise LookupError(before_id)
            else:
                older, params = "timestamp <= ?", (before,)
        cursor = await self._conn.execute(
            f"""
            SELECT * FROM (
                SELECT {_COLUMNS}, rowid AS seq
                FROM messages
                WHERE timestamp > ? AND ({older})
                ORDER BY timestamp DESC, seq DESC
                LIMIT ?
            )
            ORDER BY timestamp, seq
            """,
            (since, *params, limit)
        )
        return [_row_to_message(row) for row in await cursor.fetchall()]
