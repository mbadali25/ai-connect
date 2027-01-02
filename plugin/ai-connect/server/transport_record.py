"""Which transport, ws:// or wss://, each credential of the Bridge was seen on (ADR 0012, section 4).

One row per credential in the message store: each enrolled name ("peer:<name>",
its sessions and watchers count under it), the shared token ("shared"), the
observer token ("observer:") and the user token ("user:"). Names, times and
counts only: never a token or its hash. Revoking or replacing a token clears
its row. `ai-connect bridge tls status` reads it.

Recording changes nothing else, and nothing waits for it: a write is queued,
and one task writes the queue in order. The rows are in a database of their
own beside the message store (messages-transport.db for messages.db), so these
writes and the message store's never wait for each other's lock, and a Bridge
from before them never opens it. A write that fails or is dropped is logged (at
most once per LOG_EVERY_SECONDS) and noted in messages-transport.gap, which
`bridge tls status` reports: the rows may then be missing ws:// use.

A running Bridge holds a lock on messages-transport.lock; running() asks. The
lock ends with the process, however it ends. A Bridge that could not take it
tries again.

blockers() says why `bridge tls require` may not close ws:// on these records.
A row not written since the Bridge's latest start is not trusted for an
enrolled name: its token may have been replaced while the Bridge was stopped,
an older Bridge may have run since, or a killed one may have lost writes.
"Since the latest start" is the table transport_run, emptied at each start and
filled by the database itself, so that no clock is compared.
"""

import asyncio
import contextlib
import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable, Collection
from datetime import datetime, timedelta, timezone
from pathlib import Path

import aiosqlite

import join_codes
from bridge_time import bridge_timestamp

from .message_store import create_owner_only

logger = logging.getLogger(__name__)

PLAIN = "ws"
TLS = "wss"

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS transport_use (
        credential TEXT PRIMARY KEY,
        last_transport TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        last_plain TEXT,
        plain_open INTEGER NOT NULL DEFAULT 0
    )
    """,
    # One row: the first start that recorded anything
    "CREATE TABLE IF NOT EXISTS transport_since (id INTEGER PRIMARY KEY CHECK (id = 1), since TEXT NOT NULL)",
    # One row: the latest start that recorded anything
    "CREATE TABLE IF NOT EXISTS transport_start (id INTEGER PRIMARY KEY CHECK (id = 1), started TEXT NOT NULL)",
    # The credentials whose row was written since the latest start
    "CREATE TABLE IF NOT EXISTS transport_run (credential TEXT PRIMARY KEY)",
    # Triggers: part of the write itself. closed() leaves last_seen alone, so it marks nothing
    """
    CREATE TRIGGER IF NOT EXISTS transport_run_new AFTER INSERT ON transport_use
    BEGIN
        INSERT INTO transport_run SELECT NEW.credential
        WHERE NOT EXISTS (SELECT 1 FROM transport_run WHERE credential = NEW.credential);
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS transport_run_seen AFTER UPDATE OF last_seen ON transport_use
    BEGIN
        INSERT INTO transport_run SELECT NEW.credential
        WHERE NOT EXISTS (SELECT 1 FROM transport_run WHERE credential = NEW.credential);
    END
    """,
)
# ADR 0012, section 4: how long ws:// use still counts, and how long must have been recorded
EVIDENCE_DAYS = 14
# How long one write waits for a locked database, and stop() for the whole queue
BUSY_SECONDS = 5.0
DRAIN_SECONDS = 10.0
LOG_EVERY_SECONDS = 60.0
# How often a running Bridge tries again for a lock it did not get
LOCK_RETRY_SECONDS = 5.0
QUEUE_LIMIT = 1000


def _now() -> str:
    return bridge_timestamp(datetime.now(timezone.utc))


def record_path(db_path: Path) -> Path:
    """The records' own database, beside the message store at db_path."""
    return db_path.with_name(db_path.stem + "-transport.db")


def gap_path(db_path: Path) -> Path:
    """The note that a write to the records was lost; a file, so it can be written while the database cannot."""
    return db_path.with_name(db_path.stem + "-transport.gap")


def lock_path(db_path: Path) -> Path:
    """The file a running Bridge holds a lock on."""
    return db_path.with_name(db_path.stem + "-transport.lock")


def running(db_path: Path) -> bool:
    """Whether a Bridge keeping these records runs now. Creates nothing. OSError when that cannot be told."""
    try:
        fd = join_codes.probe_lock(lock_path(db_path))
    except FileNotFoundError:
        return False
    if fd is None:
        return True
    os.close(fd)
    return False


def gap(db_path: Path) -> str | None:
    """When a write was last lost, None when none is noted."""
    try:
        return gap_path(db_path).read_text(encoding="utf-8").strip()[:40] or "an unknown time"
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return "an unknown time"


class TransportRecord:  # pylint: disable=too-many-instance-attributes
    """The Bridge's writes: queued by the connections, written in that order by one task.

    seen, closed and forget only queue, so they can be called before start();
    what was queued is written after start() has prepared the tables.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.busy_seconds = BUSY_SECONDS
        self.drain_seconds = DRAIN_SECONDS
        self.log_every = LOG_EVERY_SECONDS
        self.lock_retry_seconds = LOCK_RETRY_SECONDS
        self._clock = clock
        # Taken before any listener is bound, so no connection of this run is older
        self._started = _now()
        self._ready = False
        self._credentials: list[str] = []
        self._db: aiosqlite.Connection | None = None
        self._db_path: Path | None = None
        self._queue: asyncio.Queue[tuple[str, tuple]] = asyncio.Queue(QUEUE_LIMIT)
        self._writer: asyncio.Task | None = None
        # The lock that says this Bridge is running, once the tables are ready
        self._running: int | None = None
        # Tries again for that lock when it was not got
        self._lock_retry: asyncio.Task | None = None
        self._failures = 0
        self._logged_at: float | None = None
        # A write was dropped on the connect path; the writer notes it
        self._dropped = False

    async def start(self, db_path: Path, credentials: Collection[str]) -> None:
        """Open the records beside the message store at db_path: make the tables, drop rows of credentials no longer configured, end what was left open, then write.

        Only for a Bridge whose ports are bound: a second start that fails to
        bind must leave the running Bridge's open counts alone.
        """
        self._db_path = db_path
        self._credentials = list(credentials)
        try:
            await self._setup()
        except Exception as error:  # pylint: disable=broad-exception-caught  # recording never stops the Bridge
            await self._lost(error)
        self._writer = asyncio.create_task(self._write_queued())

    async def _setup(self) -> None:
        """Open and prepare the database. Tried again before the next write when it fails (a locked file)."""
        if self._db is None:
            path = record_path(self._db_path)
            create_owner_only(path)
            # Autocommit: each statement is its own transaction, so a failed one holds no lock
            self._db = await aiosqlite.connect(path, timeout=self.busy_seconds, isolation_level=None)
        for statement in _SCHEMA:
            await self._db.execute(statement)
        now = _now()
        await self._db.execute("INSERT OR IGNORE INTO transport_since (id, since) VALUES (1, ?)", (now,))
        await self._db.execute("DELETE FROM transport_use WHERE credential NOT IN (SELECT value FROM json_each(?))",
                               (json.dumps(self._credentials),))
        # A Bridge that did not stop cleanly left these; they were open until some time before now
        await self._db.execute("UPDATE transport_use SET last_plain = ?, plain_open = 0 WHERE plain_open > 0", (now,))
        await self._db.execute("INSERT OR REPLACE INTO transport_start (id, started) VALUES (1, ?)", (self._started,))
        await self._db.execute("DELETE FROM transport_run")
        self._ready = True
        await self._hold_running_lock()

    async def _hold_running_lock(self) -> None:
        """Say that this Bridge runs. Without the lock it records all the same; `require` then refuses."""
        try:
            # The wait covers a `require` that is only looking
            self._running = await asyncio.to_thread(join_codes.lock_file, lock_path(self._db_path), 1.0, True)
        except Exception as error:  # pylint: disable=broad-exception-caught  # recording never stops the Bridge
            logger.warning(json.dumps({"event": "transport_lock_failed", "error": type(error).__name__,
                                       "detail": str(error)[:200]}))
            self._lock_retry = asyncio.create_task(self._retry_running_lock())

    async def _retry_running_lock(self) -> None:
        while True:
            await asyncio.sleep(self.lock_retry_seconds)
            # No wait and no thread: a cancel can then never leave a lock taken that nobody will release
            with contextlib.suppress(OSError):
                self._running = join_codes.lock_file(lock_path(self._db_path), 0, create=True)
                logger.info(json.dumps({"event": "transport_lock_taken"}))
                return

    def seen(self, credential: str, transport: str, plain_open: int) -> None:
        """A handshake or a redeemed join code. plain_open: the credential's ws:// connections open now."""
        now = _now()
        self._queue_write(
            """
            INSERT INTO transport_use (credential, last_transport, last_seen, last_plain, plain_open)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(credential) DO UPDATE SET
                last_transport = excluded.last_transport, last_seen = excluded.last_seen,
                last_plain = COALESCE(excluded.last_plain, last_plain), plain_open = excluded.plain_open
            """,
            (credential, transport, now, now if transport == PLAIN else None, plain_open),
        )

    def closed(self, credential: str, transport: str, plain_open: int) -> None:
        """A connection ended. Never makes a row: a cleared one stays cleared."""
        self._queue_write(
            "UPDATE transport_use SET last_plain = COALESCE(?, last_plain), plain_open = ? WHERE credential = ?",
            (_now() if transport == PLAIN else None, plain_open, credential),
        )

    def forget(self, credentials: Collection[str]) -> None:
        """Clear the rows of revoked or replaced tokens."""
        if credentials:
            self._queue_write("DELETE FROM transport_use WHERE credential IN (SELECT value FROM json_each(?))",
                              (json.dumps(list(credentials)),))

    async def drain(self) -> None:
        """Wait until everything queued so far is written or given up."""
        await self._queue.join()

    async def stop(self) -> None:
        """Write what is queued, for at most drain_seconds, then close."""
        if self._writer is None:
            return
        try:
            await asyncio.wait_for(self._queue.join(), self.drain_seconds)
        except asyncio.TimeoutError:  # not the builtin before Python 3.11
            await self._lost(TimeoutError(f"{self._queue.qsize() + 1} writes not done at shutdown"))
        self._writer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._writer
        self._writer = None
        if self._lock_retry is not None:
            self._lock_retry.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._lock_retry
            self._lock_retry = None
        if self._dropped:
            await self._lost(RuntimeError("write queue full"))
        if self._db is not None:
            # A failing close must not keep the message store from closing after this
            try:
                await self._db.close()
            except Exception as error:  # pylint: disable=broad-exception-caught
                await self._lost(error)
            self._db = None
        if self._running is not None:
            os.close(self._running)
            self._running = None

    def _queue_write(self, statement: str, params: tuple) -> None:
        try:
            self._queue.put_nowait((statement, params))
        except asyncio.QueueFull:
            self._dropped = True

    async def _write_queued(self) -> None:
        while True:
            statement, params = await self._queue.get()
            try:
                if self._dropped:
                    self._dropped = False
                    await self._lost(RuntimeError("write queue full"))
                if not self._ready:
                    await self._setup()
                await self._db.execute(statement, params)
            except Exception as error:  # pylint: disable=broad-exception-caught  # or recording ends unnoted
                await self._lost(error)
            finally:
                self._queue.task_done()

    async def _lost(self, error: Exception) -> None:
        """A write did not happen: note it beside the database, and log it, but not every time."""
        self._failures += 1
        noted = False
        if self._db_path is not None:
            try:
                await asyncio.to_thread(join_codes.atomic_write, gap_path(self._db_path), _now() + "\n")
                noted = True
            except Exception:  # pylint: disable=broad-exception-caught  # still logged below
                pass
        now = self._clock()
        if self._logged_at is None or now - self._logged_at >= self.log_every:
            self._logged_at = now
            logger.error(json.dumps({"event": "transport_record_failed", "error": type(error).__name__,
                                     "detail": str(error)[:200], "failures": self._failures, "noted": noted}))


def read(db_path: Path) -> tuple[str, dict[str, dict], str | None] | None:
    """(recording since, rows by credential, latest start), read-only; None when there are no records yet.

    The latest start is None in records that only a 0.2.36 Bridge wrote. Each row's "this_run" says whether it was
    written since that start; False for all in records from before 0.2.38.

    db_path: the message store's. Never creates or changes a file. sqlite3.Error when the records cannot be read.
    """
    db_path = record_path(db_path)
    if not db_path.is_file():
        return None
    db = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        db.row_factory = sqlite3.Row
        # One snapshot for all the reads: a Bridge starting in between would otherwise mix two runs
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if not {"transport_use", "transport_since"} <= tables:
            return None
        since = db.execute("SELECT since FROM transport_since WHERE id = 1").fetchone()
        if since is None:
            return None
        started = None
        if "transport_start" in tables:
            started = db.execute("SELECT started FROM transport_start WHERE id = 1").fetchone()
        this_run = set()
        if "transport_run" in tables:
            this_run = {row[0] for row in db.execute("SELECT credential FROM transport_run")}
        rows = {row["credential"]: {**dict(row), "this_run": row["credential"] in this_run}
                for row in db.execute("SELECT * FROM transport_use")}
        return since[0], rows, started[0] if started else None
    finally:
        db.close()


def blockers(
    credentials: Collection[str], record: tuple[str, dict[str, dict], str | None] | None, lost: str | None,
    now: datetime,
) -> list[tuple[str, str]]:
    """Why ws:// may not be closed yet (ADR 0012, section 4), as (credential or "", reason). Empty: it may.

    credentials: those configured now. record: read()'s. lost: gap()'s.
    """
    found: list[tuple[str, str]] = []
    cutoff = bridge_timestamp(now - timedelta(days=EVIDENCE_DAYS))
    if lost:
        found.append(("", f"the records are INCOMPLETE: a write was lost (last at {lost})"))
    if record is None:
        found.append(("", "there are no transport records: start this version of the Bridge and let the peers "
                          "connect"))
        since, rows, started = None, {}, None
    else:
        since, rows, started = record
        if since > cutoff:
            found.append(("", f"recording began {since}: {EVIDENCE_DAYS} days of records are needed"))
        if started is None:
            found.append(("", "the records do not say when the Bridge last started: restart it and let the peers "
                              "connect"))
    for credential in sorted(credentials):
        row = rows.get(credential)
        # An enrolled name is one machine; the shared, observer and user tokens may be several
        one_machine = credential.startswith("peer:")
        reason = None
        if row is None:
            reason = "never seen on either transport" if one_machine else None
        elif row["plain_open"]:
            reason = "has a ws:// connection open"
        elif row["last_transport"] == PLAIN:
            reason = f"last connected over ws:// ({row['last_seen']})"
        elif row["last_plain"] and not one_machine:
            reason = f"was seen on ws:// ({row['last_plain']}); it may be on several machines"
        elif row["last_plain"] and row["last_plain"] > cutoff:
            reason = f"was seen on ws:// in the last {EVIDENCE_DAYS} days ({row['last_plain']})"
        elif one_machine and started is not None and not row["this_run"]:
            reason = (f"not seen since the Bridge last started ({started}): its token may have been replaced, or "
                      "ws:// use missed, since")
        if reason:
            found.append((credential, reason))
    return found
