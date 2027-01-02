"""Low findings of the third security review of the allow-list (CLDDEV-408)."""

import json
import sqlite3

import pytest
import test_server_harness as h
from test_server_allow_list import EXT, MAIN, ask, bridge, drain, peers, sync

import join_codes
from config_loader import MAX_FRAME_DEPTH


def nested(depth: int) -> str:
    """A context depth levels deep, as JSON text: building it takes no recursion."""
    return '{"a":' * depth + "1" + "}" * depth


# ---- 1: a deeply nested row stored before frames had a depth limit


@pytest.mark.parametrize(("depth", "kept"), [(MAX_FRAME_DEPTH - 1, True), (MAX_FRAME_DEPTH + 1, False),
                                             (1200, False), (100_000, False)])
@sync
async def test_a_deeply_nested_stored_context_does_not_drop_its_recipient(tmp_path, depth, kept):
    async with bridge(tmp_path) as server:
        async with peers(server, EXT) as (ext,):
            await h.send(ext, type="message", to=MAIN, content="hi", context={"excerpt": "x"})
            await drain(ext)
        with sqlite3.connect(tmp_path / "messages.db") as db:
            db.execute("UPDATE messages SET context = ?", (nested(depth),))
        db.close()
        async with peers(server, MAIN) as (main,):
            message = (await h.recv_type(main, "unread"))["messages"][0]
            assert message["content"] == "hi"
            assert message["context"] == (json.loads(nested(depth)) if kept else None)
            assert (await ask(main, "history", type="history", peer=EXT))["messages"][0]["content"] == "hi"


# ---- 2: the hint of a refused enrolment


def test_every_command_in_the_restrict_first_hint_names_the_peer():
    hint = join_codes.restrict_first("guest")
    assert "{" not in hint
    assert "bridge allow --name guest --to NAME" in hint and "bridge token --name guest --unrestricted" in hint


# ---- 3: content that is not a string

NOT_TEXT = ["null", "NaN", '{"a": 1}', "[1]", "[]", "{}", "1" + "0" * 30, "7", "1.5", "true"]


@pytest.mark.parametrize("content", NOT_TEXT)
@sync
async def test_content_that_is_not_a_string_is_refused_and_the_sender_stays(tmp_path, content):
    async with bridge(tmp_path) as server, peers(server, EXT, MAIN) as (ext, main):
        await drain(main)
        await ext.send('{"type": "message", "to": "%s", "content": %s}' % (MAIN, content))
        assert "content" in (await h.recv_type(ext, "error"))["error"]
        assert await drain(main) == []
        await h.send(ext, type="message", to=MAIN, content="still here")
        assert (await h.recv_type(main, "message"))["content"] == "still here"
    with sqlite3.connect(tmp_path / "messages.db") as db:
        assert db.execute("SELECT content FROM messages").fetchall() == [("still here",)]
    db.close()


@pytest.mark.parametrize("content", NOT_TEXT)
@sync
async def test_a_users_content_that_is_not_a_string_is_refused_too(tmp_path, content):
    async with bridge(tmp_path) as server, peers(server, MAIN) as (main,):
        async with h.connect(server, h.USER_TOKEN) as user:
            await user.send('{"type": "user_send", "as": "max", "to": ["%s"], "content": %s}' % (MAIN, content))
            assert "content" in (await h.recv_type(user, "error"))["error"]
            assert await drain(main) == []
            await ask(user, "user_sent", type="user_send", **{"as": "max"}, to=[MAIN], content="still here")
        assert (await h.recv_type(main, "message"))["content"] == "still here"


@pytest.mark.parametrize("extra", [{"content": ""}, {}])
@sync
async def test_an_empty_or_absent_content_is_sent_as_before(tmp_path, extra):
    async with bridge(tmp_path) as server, peers(server, EXT, MAIN) as (ext, main):
        await h.send(ext, type="message", to=MAIN, **extra)
        assert (await h.recv_type(main, "message"))["content"] == ""
