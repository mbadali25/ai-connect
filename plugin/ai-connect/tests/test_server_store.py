"""MessageStore: owner-only database file and the per-peer storage cap."""

import asyncio
import os
import stat
import sys

import test_server_harness as h  # noqa: F401  (sets sys.path)  # pylint: disable=unused-import

import pytest

from server.message_store import MessageStore


def test_db_created_owner_only(tmp_path):
    async def run():
        store = MessageStore(str(tmp_path / "sub" / "messages.db"))
        await store.connect()
        await store.close()

    asyncio.run(run())
    path = tmp_path / "sub" / "messages.db"
    assert path.exists()
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    else:
        # Windows: chmod only toggles read-only; best effort keeps it writable
        assert os.access(path, os.W_OK)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permission bits")
def test_existing_db_tightened(tmp_path):
    path = tmp_path / "messages.db"
    path.touch()
    os.chmod(path, 0o644)

    async def run():
        store = MessageStore(str(path))
        await store.connect()
        await store.close()

    asyncio.run(run())
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_cap_keeps_newest_per_sender(tmp_path):
    async def run():
        store = MessageStore(str(tmp_path / "m.db"), max_stored_per_peer=3)
        await store.connect()
        for i in range(5):
            await store.store("A:x", "B:y", f"m{i}", None, delivered=False)
        await store.store("C:z", "B:y", "other", None, delivered=False)
        history = await store.get_history("A:x", "B:y", 50)
        unread = await store.get_unread("B:y")
        await store.close()
        return history, unread

    history, unread = asyncio.run(run())
    assert [m["content"] for m in history] == ["m2", "m3", "m4"]
    # Another sender's messages are untouched by A's cap
    assert "other" in [m["content"] for m in unread]


def test_cap_zero_means_unlimited(tmp_path):
    async def run():
        store = MessageStore(str(tmp_path / "m.db"), max_stored_per_peer=0)
        await store.connect()
        for i in range(5):
            await store.store("A:x", "B:y", f"m{i}", None, delivered=True)
        history = await store.get_history("A:x", "B:y", 50)
        await store.close()
        return history

    assert len(asyncio.run(run())) == 5


def _stored_at(tmp_path, monkeypatch, stamps, query):
    """query(store) after storing m0, m1, ... at the given timestamps."""
    clock = iter(stamps)
    monkeypatch.setattr("server.message_store.bridge_timestamp", lambda _moment: next(clock))

    async def run():
        store = MessageStore(str(tmp_path / "m.db"))
        await store.connect()
        for i in range(len(stamps)):
            await store.store("A:x", "B:y", f"m{i}", None, delivered=False)
        answer = await query(store)
        await store.close()
        return answer

    return asyncio.run(run())


T0, T1 = "2026-01-03T14:30:45.123Z", "2026-01-03T14:30:45.124Z"


# Timestamps have millisecond resolution, so messages sent in a burst share one
@pytest.mark.parametrize("stamps", [[T0, T0, T1], [T0, T1, T1], [T0, T0, T0]])
@pytest.mark.parametrize("query", [
    lambda store: store.get_history("A:x", "B:y", 2),
    lambda store: store.history_all("", None, 2),
], ids=["get_history", "history_all"])
def test_limit_keeps_the_last_stored_when_timestamps_tie(tmp_path, monkeypatch, stamps, query):
    history = _stored_at(tmp_path, monkeypatch, stamps, query)
    assert [m["content"] for m in history] == ["m1", "m2"]


async def _pages(store, limit):
    """Every message, paged back by the cursor of each page's oldest message."""
    seen, before, before_id = [], None, None
    for _ in range(20):
        page = await store.history_all("", before, limit, before_id)
        if not page:
            return seen
        seen = [m["content"] for m in page] + seen
        before, before_id = page[0]["timestamp"], page[0]["id"]
    raise AssertionError(f"paging does not end: {seen}")


@pytest.mark.parametrize("limit", [1, 2, 3])
# The last: the clock stepped back between two messages
@pytest.mark.parametrize("stamps", [[T0, T0, T0, T0, T0], [T0, T0, T1, T1, T1], [T1, T1, T0, T0, T1]])
def test_history_all_cursor_pages_every_message_once(tmp_path, monkeypatch, stamps, limit):
    seen = _stored_at(tmp_path, monkeypatch, stamps, lambda store: _pages(store, limit))
    ordered = [f"m{i}" for _, i in sorted((stamp, i) for i, stamp in enumerate(stamps))]
    assert seen == ordered


def test_history_all_before_alone_stays_exclusive(tmp_path, monkeypatch):
    page = _stored_at(tmp_path, monkeypatch, [T0, T1, T1], lambda store: store.history_all("", T1, 5))
    assert [m["content"] for m in page] == ["m0"]


def test_history_all_cursor_of_a_deleted_message_repeats_rather_than_skips(tmp_path, monkeypatch):
    async def query(store):
        page = await store.history_all("", T1, 5, "deleted-id")
        with pytest.raises(LookupError):
            await store.history_all("", None, 5, "deleted-id")
        return page

    page = _stored_at(tmp_path, monkeypatch, [T0, T1, T1], query)
    assert [m["content"] for m in page] == ["m0", "m1", "m2"]


def test_history_all_cursor_keeps_since_exclusive(tmp_path, monkeypatch):
    async def query(store):
        newest = (await store.history_all("", None, 1))[0]
        return await store.history_all(T0, newest["timestamp"], 5, newest["id"])

    page = _stored_at(tmp_path, monkeypatch, [T0, T1, T1], query)
    assert [m["content"] for m in page] == ["m1"]


def test_latest_to_since_is_the_last_stored_when_timestamps_tie(tmp_path, monkeypatch):
    latest = _stored_at(tmp_path, monkeypatch, [T0, T0, T0], lambda store: store.latest_to_since("B:y", ""))
    assert latest["content"] == "m2"


def test_unread_keeps_stored_order_when_timestamps_tie(tmp_path, monkeypatch):
    unread = _stored_at(tmp_path, monkeypatch, [T0, T0, T0], lambda store: store.get_unread("B:y"))
    assert [m["content"] for m in unread] == ["m0", "m1", "m2"]


def test_chmod_owner_only_requested_on_every_platform(tmp_path, monkeypatch):
    calls = []
    real_chmod = os.chmod

    def spy(path, mode, *args, **kwargs):
        calls.append((str(path), mode))
        return real_chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", spy)
    path = tmp_path / "messages.db"

    async def run():
        store = MessageStore(str(path))
        await store.connect()
        await store.close()

    asyncio.run(run())
    assert (str(path), 0o600) in calls
