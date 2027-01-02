"""CLDDEV-272, ADR 0012 section 2: a new Bridge config is written with server.tls.required true.

Must-allow and must-refuse: only the run that creates the file sets the key. An existing config keeps the
listeners it has, whatever it says or leaves out. Every test works on a tmp_path config.
"""

import asyncio
import re
import sys
from pathlib import Path

import pytest

import bridge_tls
import installer
from config_loader import client_settings, server_settings
from server.main import build_server
from test_ops_installer import answer_with, full_config, read_yaml, write_yaml

# client/ goes last: its server.py must not shadow the repo's server package
sys.path.append(str(Path(__file__).resolve().parents[1] / "client"))

import bridge_client  # noqa: E402  pylint: disable=wrong-import-position,import-error


@pytest.fixture
def config_path(tmp_path):
    return tmp_path / "config.yaml"


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    """Never the real ~/.claude/settings.json or ~/.config/ai-connect/*.token."""
    monkeypatch.setattr(installer, "CLAUDE_SETTINGS", tmp_path / "settings.json")
    monkeypatch.setitem(installer.TOKEN_PATHS, "observer", tmp_path / "observer.token")
    monkeypatch.setitem(installer.TOKEN_PATHS, "user", tmp_path / "user.token")


def new_bridge(monkeypatch, config_path) -> dict:
    answer_with(monkeypatch, "bridge-host", "127.0.0.1")
    installer.write_config(server=True, config_path=config_path)
    return read_yaml(config_path)


def test_a_new_bridge_config_requires_tls(monkeypatch, config_path, capsys):
    saved = new_bridge(monkeypatch, config_path)

    assert saved["server"]["tls"] == {"required": True}
    assert not server_settings(saved).plain_enabled
    assert saved["client"]["bridge_url"] == "wss://127.0.0.1:10000"
    assert installer.bridge_ports(config_path) == ([10000], [9999])
    assert "allow-plain" in capsys.readouterr().out  # how to serve ws:// again is said where it is decided


def test_a_new_bridge_serves_its_own_peer_over_wss_and_no_ws_listener(monkeypatch, config_path, tmp_path):
    saved = new_bridge(monkeypatch, config_path)
    saved["server"]["port"] = 0  # a random free port
    peer = client_settings(read_yaml(config_path))

    async def go():
        server = build_server(server_settings(saved), db_path=str(tmp_path / "messages.db"), config_path=config_path)
        await server.start()
        client = bridge_client.BridgeClient(host=peer.host, port=server.tls_bound_port, peer_name=peer.name,
                                            token=peer.token, fingerprint=peer.fingerprint)
        plain = bridge_client.BridgeClient(host=peer.host, port=server.tls_bound_port, peer_name=peer.name,
                                           token=peer.token)
        try:
            return server.plain, await client.connect(), await plain.connect()
        finally:
            await client.disconnect()
            await plain.disconnect()
            await server.stop()

    assert asyncio.run(go()) == (False, True, False)


def test_a_new_client_config_gets_no_server_tls(monkeypatch, config_path):
    answer_with(monkeypatch, "laptop", "100.64.0.1", "a" * 64)
    installer.write_config(server=False, config_path=config_path, plain=True)

    assert "tls" not in read_yaml(config_path)["server"]


@pytest.mark.parametrize("tls", [None, {"required": False}, {"enabled": False}, {"port": 23456}],
                         ids=["no-key", "required-false", "tls-off", "tls-port-alone"])
def test_a_rerun_leaves_an_existing_bridge_config_as_it_is(config_path, tls):
    overrides = {} if tls is None else {"server.tls": tls}
    write_yaml(config_path, full_config(**overrides))
    before = config_path.read_bytes()

    installer.write_config(server=True, config_path=config_path)

    assert config_path.read_bytes() == before
    assert server_settings(read_yaml(config_path)).plain_enabled


def test_a_config_without_the_key_does_not_require_tls_by_code_default():
    """What every upgraded Bridge relies on: the code default stays false, and the template does not carry it."""
    example = installer._example()  # pylint: disable=protected-access
    assert "tls" not in example["server"]  # as a key there, check_config would want it in every existing config
    assert server_settings(example).plain_enabled


@pytest.mark.parametrize("tls", [{"enabled": False}, {"required": False}], ids=["tls-off", "required-false"])
def test_what_the_template_says_about_tls_wins(monkeypatch, config_path, tls):
    example = installer._example  # pylint: disable=protected-access

    def edited():
        config = example()
        config["server"]["tls"] = dict(tls)
        return config

    monkeypatch.setattr(installer, "_example", edited)
    saved = new_bridge(monkeypatch, config_path)

    assert saved["server"]["tls"] == tls
    assert server_settings(saved).plain_enabled


def test_a_certificate_that_cannot_be_made_leaves_no_required_config(monkeypatch, config_path):
    def fail(*_args, **_kwargs):
        raise bridge_tls.TlsError("no certificate")

    monkeypatch.setattr(bridge_tls, "ensure", fail)
    with pytest.raises(SystemExit, match=re.escape("no certificate")):
        new_bridge(monkeypatch, config_path)

    assert not config_path.exists()
