"""CLDDEV-326: a falsy auth: or auth.token is not read as left out, and root_policy quotes no config value.

Must-refuse: auth.token of 0, false, [] or {}; auth: of [], false, 0 or ""; a tagged or misplaced
install.allow_root. Must-allow: auth: and auth.token left out, null or empty; a tagged value that is right.
"""

import pytest

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
import join_codes as jc
import root_policy
import test_auth_peers_rules as rules
from config_loader import auth_refusal, config_refusal
from test_auth_peers_rules import ai, config_tool, make_config, snapshot  # noqa: F401
from test_followups_326 import tool_at, with_auth  # noqa: F401

installer = rules.installer
no_real_files = rules.no_real_files

NOT_MAPPINGS = pytest.mark.parametrize("auth", [[], False, 0, ""], ids=["list", "false", "zero", "empty-string"])


@NOT_MAPPINGS
@pytest.mark.parametrize("server", [True, False], ids=["server", "no-server"])
def test_a_falsy_auth_that_is_not_a_mapping_is_refused(make_config, auth, server):  # noqa: F811
    config = jc.read_config(with_auth(make_config, auth))
    if not server:
        del config["server"]
    assert "auth: is not a mapping" in config_refusal(config)
    if server:
        assert auth_refusal(config) == "auth: is not a mapping"


@NOT_MAPPINGS
@pytest.mark.parametrize("server", [True, False], ids=["server", "no-server"])
def test_status_fails_on_a_falsy_auth_that_is_not_a_mapping(capsys, make_config, auth, server):  # noqa: F811
    path = with_auth(make_config, auth)
    if not server:
        config = jc.read_config(path)
        del config["server"]
        jc.write_config(path, config)
    code, out, err = ai(capsys, path, "status", "--offline")
    assert code == 1 and "the Bridge refuses this config: auth: is not a mapping" in out, out + err


@NOT_MAPPINGS
def test_commands_write_nothing_over_a_falsy_auth(capsys, make_config, tool_at, auth):  # noqa: F811
    path = with_auth(make_config, auth)
    tool_at(path)
    before = snapshot(path.parent)
    facts = config_tool.cmd_inspect(None)
    assert facts["auth_unreadable"] and facts["serves"] and facts["auth_refusal"]
    code, out, err = ai(capsys, path, "bridge", "token", "--name", "desk")
    assert code != 0 and "auth: is not a mapping" in err, out + err
    with pytest.raises(SystemExit) as refused:
        installer.create_token("observer", path)
    assert "auth: is not a mapping" in str(refused.value.code)
    assert snapshot(path.parent) == before


@pytest.mark.parametrize("auth", [None, {}], ids=["null", "empty"])
def test_an_empty_auth_is_still_taken(make_config, auth):  # noqa: F811
    config = jc.read_config(with_auth(make_config, auth))
    assert config_refusal(config) is None
    del config["auth"]
    assert config_refusal(config) is None


@pytest.mark.parametrize("text", [
    "install:\n  allow_root: !!int SEKRIT\n",
    "install:\n  allow_root: !!float SEKRIT\n",
    "install:\n  allow_root: !!bool SEKRIT\n",
    "install:\n  allow_root: !!timestamp SEKRIT\n",
    "install:\n  allow_root: !!str SEKRIT\n",
    "install:\n  allow_root: !!binary U0VLUklU\n",
    "install:\n  allow_root: SEKRIT\n",
    "install:\n  allow_root: [SEKRIT]\n",
    "install: SEKRIT\n",
    "install: !!set {SEKRIT: null}\n",
    "client:\n  token: !!int SEKRIT\n",
], ids=["int", "float", "bool", "timestamp", "str", "binary", "plain", "list", "install-scalar", "install-set",
        "another-key"])
def test_an_unusable_config_is_refused_without_its_value(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(root_policy.RootPolicyError) as refused:
        root_policy.config_value(path)
    message = str(refused.value)
    assert "SEKRIT" not in message.upper() and "U0VLUKLU" not in message.upper()
    assert str(path) in message
    # No chained exception: a traceback would print PyYAML's text, which quotes the value
    assert refused.value.__cause__ is None
    assert refused.value.__suppress_context__ or refused.value.__context__ is None


@pytest.mark.parametrize("text, value", [("!!bool true", True), ("!!str no", False), ("false", False)])
def test_a_usable_tagged_allow_root_is_read(tmp_path, text, value):
    path = tmp_path / "config.yaml"
    path.write_text(f"install:\n  allow_root: {text}\n", encoding="utf-8")
    assert root_policy.config_value(path) is value
