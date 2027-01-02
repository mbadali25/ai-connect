"""CLDDEV-326: the host-move merge and installer.py read auth: the way the Bridge does.

Must-refuse: merge-auth over an auth: that is not a mapping or a non-string auth.token, in the backup or the
local file, writing nothing; a value under the wrong !! tag, never quoted; check_config over an auth: that is
not a mapping. Must-allow: auth: left out, null or a mapping; a token file written into a null auth:.
"""

import sys
from pathlib import Path

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
import join_codes as jc
import test_auth_peers_rules as rules
from config_loader import config_refusal
from test_auth_peers_rules import base_config, make_config  # noqa: F401

sys.path.append(str(Path(__file__).resolve().parent.parent / "deploy"))
import bridge_move_config  # noqa: E402  pylint: disable=wrong-import-position,import-error

installer = rules.installer
no_real_files = rules.no_real_files

HASH = "a" * 64
GOOD = {"peers": {"desk": HASH}, "observer_token_sha256": "b" * 64}
SIDE = pytest.mark.parametrize("side", ["backup", "local"])
BAD_AUTH = {"list": [], "false": False, "zero": 0, "empty-string": "", "text": "fake-value", "number": 5,
            "token-zero": {"token": 0}, "token-false": {"token": False}, "token-list": {"token": []},
            "peers-text": {"peers": "desk"}}


def files(tmp_path, side, text):
    """A backup and a local config.yaml, the one named by side holding text. The local one also has the
    server.port `deploy bridge` writes: without it the Bridge would refuse the merged result."""
    paths = {name: tmp_path / f"{name}.yaml" for name in ("backup", "local")}
    for name, path in paths.items():
        body = text if name == side else yaml.safe_dump({"auth": GOOD, "client": {"name": "hub"}})
        path.write_text(body + ("server:\n  port: 9999\n" if name == "local" else ""), encoding="utf-8")
    return paths


def merge(tmp_path, paths):
    out = tmp_path / "out.yaml"
    return out, ["merge-auth", "--backup", str(paths["backup"]), "--local", str(paths["local"]), "--out", str(out)]


@SIDE
@pytest.mark.parametrize("auth", BAD_AUTH.values(), ids=BAD_AUTH)
def test_merge_refuses_an_auth_the_bridge_refuses(tmp_path, side, auth):
    paths = files(tmp_path, side, yaml.safe_dump({"auth": auth}))
    out, argv = merge(tmp_path, paths)
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.main(argv)
    message = str(refused.value.code)
    assert str(paths[side]) in message and "auth" in message and "fake-value" not in message
    assert not out.exists()


@SIDE
@pytest.mark.parametrize("value", ["!!int FAKESECRET", "!!float FAKESECRET", "!!bool FAKESECRET",
                                   "!!timestamp FAKESECRET"], ids=["int", "float", "bool", "timestamp"])
def test_merge_never_quotes_a_value_under_a_wrong_tag(tmp_path, capsys, side, value):
    paths = files(tmp_path, side, f"auth:\n  token: {value}\n")
    out, argv = merge(tmp_path, paths)
    with pytest.raises(SystemExit) as refused:
        bridge_move_config.main(argv)
    captured = capsys.readouterr()
    message = str(refused.value.code)
    assert str(paths[side]) in message and "FAKESECRET" not in (message + captured.out + captured.err).upper()
    # No chained exception: a traceback would quote the value
    assert refused.value.__suppress_context__ or refused.value.__context__ is None
    assert not out.exists()


@SIDE
@pytest.mark.parametrize("text", ["client:\n  name: hub\n", "auth:\n", "auth: {}\n", "auth:\n  token: ''\n",
                                  "auth:\n  token:\n", "auth:\n  token: fake-value\n"],
                         ids=["left-out", "null", "empty", "empty-token", "null-token", "text-token"])
def test_merge_takes_an_auth_the_bridge_takes(tmp_path, side, text):
    out, argv = merge(tmp_path, files(tmp_path, side, text))
    assert bridge_move_config.main(argv) == 0 and out.exists()


def test_merge_keeps_the_role_hashes(tmp_path):
    out, argv = merge(tmp_path, files(tmp_path, "local", "client:\n  name: hub\n"))
    assert bridge_move_config.main(argv) == 0
    assert yaml.safe_load(out.read_text(encoding="utf-8"))["auth"] == GOOD


@pytest.mark.parametrize("auth", [[], False, 0, "", "fake-value", ["fake-value"]],
                         ids=["list", "false", "zero", "empty-string", "text", "full-list"])
def test_check_config_refuses_an_auth_that_is_not_a_mapping(tmp_path, auth):
    path = tmp_path / "config.yaml"
    jc.write_config(path, {**base_config({}), "auth": auth})
    with pytest.raises(SystemExit) as refused:
        installer.check_config(path, server=False)
    assert "auth: is not a mapping" in str(refused.value.code) and "fake-value" not in str(refused.value.code)


@pytest.mark.parametrize("auth", [None, {}], ids=["null", "empty"])
def test_check_config_takes_an_empty_auth_on_a_client(tmp_path, auth):
    path = tmp_path / "config.yaml"
    jc.write_config(path, {**base_config({}), "auth": auth})
    installer.check_config(path, server=False)


@pytest.mark.parametrize("role", ["observer", "user"])
def test_a_role_token_is_written_into_a_null_auth(make_config, role):  # noqa: F811
    path = make_config({})
    jc.write_config(path, {**jc.read_config(path), "auth": None})
    installer.create_token(role, path)
    config = jc.read_config(path)
    token = installer.TOKEN_PATHS[role].read_text(encoding="utf-8").strip()
    assert config["auth"] == {f"{role}_token_sha256": installer._token_sha256(token)}  # pylint: disable=protected-access
    assert config_refusal(config) is None
