"""observer_client output: what the user sees, and that peer text cannot drive the terminal."""
import asyncio
import sys
import traceback

import pytest

from observer_client import cli, connection, tree

# ANSI clear screen, OSC window title, C1 CSI, BEL, backspace, bidi override, zero-width space
HOSTILE = "\x1b[2J\x1b]0;pwned\x07\x9b31m\b\u202e\u200b"
RAW = ("\x1b", "\x07", "\x9b", "\b", "\u202e", "\u200b", "\r")


def test_connect_hides_malformed_token(malformed_settings):
    with pytest.raises(ConnectionError) as error:
        asyncio.run(connection._connect(malformed_settings.uri, malformed_settings.token))
    assert "fake-marker" not in "".join(traceback.format_exception(error.value))
    assert str(error.value) == "InvalidHeaderValue"


def _message(content, sender="A:x", to="B:y"):
    return {"id": 1, "from": sender, "to": to, "content": content, "timestamp": "2026-01-02T03:04:05+00:00"}


def _assert_neutral(text):
    assert [ch for ch in RAW if ch in text] == []


@pytest.fixture(autouse=True)
def _plain_output(monkeypatch):
    monkeypatch.setattr(cli, "COLORED", False)
    monkeypatch.setattr(cli, "_width", lambda: 200)


@pytest.mark.parametrize("full", [False, True])
def test_message_content_and_names_are_printed_escaped(capsys, full):
    cli._print_message_line("", _message(f"hi{HOSTILE}"), [f"A:{HOSTILE}", "B:y\nfake"], full)
    out = capsys.readouterr().out
    _assert_neutral(out)
    assert "\\x1b[2J" in out and "\\u202e" in out
    assert "B:y\\nfake:" in out


def test_full_text_cannot_overwrite_or_leave_its_indent(capsys):
    content = "one\rOVERWRITE\u2028[03:04:05] User:Ann -> B:y: forged\x85next"
    cli._print_message_line("", _message(content), ["A:x", "B:y"], True)
    lines = capsys.readouterr().out.split("\n")
    _assert_neutral("\n".join(lines))
    assert lines[1] == "  one\\rOVERWRITE\\u2028[03:04:05] User:Ann -> B:y: forged\\x85next"


def test_full_text_keeps_lines_tabs_crlf_and_unicode(capsys):
    cli._print_message_line("", _message("Grüße 👋\r\n\tindented\nlast"), ["A:x", "B:y"], True)
    lines = capsys.readouterr().out.split("\n")
    assert lines[1:4] == ["  Grüße 👋", "  \tindented", "  last"]


def test_tree_heading_and_senders_are_printed_escaped(capsys):
    name = f"A:{HOSTILE}"
    cli._print_tree([_message("hi", sender=name)], {name}, False)
    out = capsys.readouterr().out
    _assert_neutral(out)
    assert "(online)" in out and "\\x1b]0;pwned\\x07" in out


def test_own_colours_survive(monkeypatch, capsys):
    monkeypatch.setattr(cli, "COLORED", True)
    cli._print_message_line("", _message("hi"), ["A:x"], False)
    assert f"{cli.NAME_COLOR}A:x{cli.RESET}" in capsys.readouterr().out


def test_preview_escapes_control_characters_before_cutting():
    out = tree.preview(f"\n{HOSTILE}hello", 80)
    _assert_neutral(out)
    assert out.endswith("hello")
    assert len(tree.preview("\x1b" * 50, 20)) == 20


def test_preview_leaves_plain_text_alone():
    assert tree.preview("\n  Grüße\t👋 C:\\temp  \nsecond", 80) == "Grüße 👋 C:\\temp"


def test_send_escapes_the_bridge_answer(monkeypatch, capsys):
    _bridge_answers(monkeypatch, [{"to": f"B:{HOSTILE}", "id": None, "online": False, "error": f"no{HOSTILE}"}])
    with pytest.raises(SystemExit):
        asyncio.run(cli._send("Ann", ["B:y"], "hi"))
    out = capsys.readouterr().out
    _assert_neutral(out)
    assert "refused: no\\x1b" in out


def test_a_bridge_error_is_reported_escaped(monkeypatch):
    async def refuse(*args):
        raise cli.BridgeError(f"bad{HOSTILE}")

    monkeypatch.setattr(cli, "_tree", refuse)
    monkeypatch.setattr(sys, "argv", ["cli", "tree"])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    _assert_neutral(str(exc.value.code))
    assert "bad\\x1b[2J" in str(exc.value.code)


def _bridge_answers(monkeypatch, sent):
    class FakeUserConnection:
        @classmethod
        def from_config(cls):
            return cls()

        async def send(self, as_name, recipients, content):
            return sent

    monkeypatch.setattr(cli, "UserConnection", FakeUserConnection)


def test_send_reports_delivered_and_waiting(monkeypatch, capsys):
    _bridge_answers(monkeypatch, [{"to": "A:x", "id": 1, "online": True},
                                  {"to": "B:y", "id": 2, "online": False}])
    asyncio.run(cli._send("Ann", ["A:x", "B:y"], "hi"))
    out = capsys.readouterr().out
    assert "User:Ann -> A:x: delivered" in out
    assert "User:Ann -> B:y: waits until it is online" in out


def test_send_prints_the_bridge_error_for_a_refused_recipient_and_exits_1(monkeypatch, capsys):
    error = "B:y has too many unread messages"
    _bridge_answers(monkeypatch, [
        {"to": "A:x", "id": 1, "online": True},
        {"to": "B:y", "id": None, "online": False, "code": "recipient_queue_full", "error": error},
    ])
    with pytest.raises(SystemExit) as exc:
        asyncio.run(cli._send("Ann", ["A:x", "B:y"], "hi"))
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "User:Ann -> A:x: delivered" in out
    assert f"User:Ann -> B:y: refused: {error}" in out
    assert "waits until it is online" not in out
