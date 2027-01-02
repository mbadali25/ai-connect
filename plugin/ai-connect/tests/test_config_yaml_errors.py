"""Malformed config must be safe even when startup prints an uncaught exception."""

import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

import pytest
import yaml

import config_loader
import join_codes
from client.bridge_client import BridgeClient
from server.main import read_config_to_start

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "fake-CLDDEV427-marker"


@pytest.mark.parametrize("entry", [
    ["client/server.py"],
    ["-c", "import runpy; runpy.run_path('integrations/claude-code/aiconnect_watch.py')['peer_settings']('fake')"],
])
def test_startup(tmp_path, entry):
    folder = tmp_path / ".config" / "ai-connect"
    folder.mkdir(parents=True)
    (folder / "config.yaml").write_text(f"client:\n  token: @{TOKEN}\n", encoding="utf-8")
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    result = subprocess.run([sys.executable, *entry], cwd=ROOT, env=env, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=30, check=False)
    assert result.returncode != 0
    logs = "".join(path.read_text(encoding="utf-8") for path in folder.rglob("*.log*"))
    assert TOKEN not in result.stdout + result.stderr + logs
    assert "ScannerError" in result.stderr and "line 2" in result.stderr


@pytest.fixture
def broken_config(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(f"client:\n  token: @{TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(config_loader, "CONFIG_PATH", path)


def test_token_reload_warning(broken_config, caplog):
    client = BridgeClient("localhost", 1, "Me", "fake-old", reload_token=config_loader.load_config)
    client._refresh_token()
    assert "Cannot reload client token: ScannerError" in caplog.messages
    assert TOKEN not in caplog.text


def test_start_refused_reason(broken_config, caplog):
    with pytest.raises(SystemExit):
        read_config_to_start()
    assert json.loads(caplog.messages[-1])["reason"] == "ScannerError"
    assert TOKEN not in caplog.text


def test_unknown_location(monkeypatch):
    def fail(_text):
        raise yaml.YAMLError(TOKEN)

    monkeypatch.setattr(config_loader, "load_strictly", fail)
    with pytest.raises(yaml.YAMLError) as caught:
        config_loader.read_yaml("")
    assert caught.value.problem_mark is None
    assert str(caught.value) == "YAMLError"
    assert join_codes.yaml_error_place(caught.value) == "not valid YAML"


@pytest.mark.parametrize(("value", "kind"), [
    (f"@{TOKEN}", "ScannerError"),
    (f"[{TOKEN}}}", "ParserError"),
    (f"{TOKEN}\x00", "ReaderError"),
    (f"*{TOKEN}", "ComposerError"),
    (f"!{TOKEN} invalid", "ConstructorError"),
])
def test_yaml_error(value, kind):
    with pytest.raises(yaml.YAMLError) as caught:
        config_loader.read_yaml(f"client:\r\n  token: {value}\n")
    error = caught.value
    assert type(error).__name__ == kind
    assert TOKEN not in "".join(traceback.format_exception(error))
    assert error.__cause__ is error.__context__ is None
    mark = error.problem_mark
    assert mark.line == 1 and mark.column >= 9
    assert getattr(mark, "buffer", None) is None
    assert str(error) == f"{kind} at line 2, column {mark.column + 1}"


@pytest.mark.parametrize("bad_byte", [b"\x00", b"\xff"])
def test_reader_byte_input(bad_byte):
    prefix = f"  token: é{TOKEN}"
    data = f"client:\n{prefix}".encode() + bad_byte
    with pytest.raises(yaml.YAMLError) as caught:
        config_loader.read_yaml(data)
    assert str(caught.value) == f"ReaderError at line 2, column {len(prefix) + 1}"
    assert caught.value.__cause__ is caught.value.__context__ is None


def test_tag_value_error():
    with pytest.raises(ValueError) as caught:
        config_loader.read_yaml(f"client:\n  token: !!int {TOKEN}\n")
    assert TOKEN not in "".join(traceback.format_exception(caught.value))
    assert caught.value.__cause__ is caught.value.__context__ is None


def test_valid_config(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    path.write_text(f"client:\n  token: {TOKEN}\n", encoding="utf-8")
    monkeypatch.setattr(config_loader, "CONFIG_PATH", path)
    assert config_loader.load_config() == {"client": {"token": TOKEN}}
