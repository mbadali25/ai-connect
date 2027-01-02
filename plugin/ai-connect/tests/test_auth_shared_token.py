"""auth.token is read one way by the Bridge and by every command that writes or reports the config (CLDDEV-310).

An unquoted number is not a string: the Bridge cannot build its auth table from it, so it keeps the old one.
Must-refuse: a non-string auth.token (a falsy one too), with the shared token on or off, and a revocation is not reported as in
effect. Must-allow: a quoted number, and an auth.token that is left out or empty.
"""

import pytest

import test_auth_peers_rules as rules
from config_loader import auth_refusal
from test_auth_peers_rules import OTHER, ai, base_config, jc, loads, make_config, snapshot  # noqa: F401

installer = rules.installer
no_real_files = rules.no_real_files

NOT_STRINGS = {"int": 8675309, "float": 86753.09, "bool": True, "list": [8675309], "mapping": {"a": 8675309}}
SWITCH = pytest.mark.parametrize("allow", [False, True], ids=["shared-off", "shared-on"])


@pytest.fixture
def with_token(make_config):  # noqa: F811
    def make(token, allow, peers):
        path = make_config(peers)
        config = jc.read_config(path)
        config["auth"].update(token=token, allow_shared_token=allow)
        jc.write_config(path, config)
        return path
    return make


@SWITCH
@pytest.mark.parametrize("token", NOT_STRINGS.values(), ids=NOT_STRINGS)
def test_a_non_string_token_is_refused_by_the_bridge_and_by_the_report(with_token, token, allow):
    path = with_token(token, allow, {})
    assert not loads(path)
    why = auth_refusal(jc.read_config(path))
    assert why and "auth.token" in why
    assert "8675" not in why


@SWITCH
def test_cli_revoke_says_it_has_not_taken_effect(capsys, with_token, allow):
    path = with_token(8675309, allow, {"desk": OTHER})
    code, out, err = ai(capsys, path, "bridge", "revoke", "--name", "desk")
    assert code != 0, out
    assert "old auth list" in err
    assert "within a few seconds" not in out
    assert "8675309" not in out + err


def test_installer_revoke_says_it_has_not_taken_effect(with_token):
    path = with_token(8675309, False, {"desk": OTHER})
    with pytest.raises(SystemExit) as refused:
        installer.revoke_peer("desk", path)
    assert "old auth list" in str(refused.value.code)


def test_cli_token_and_list_refuse_it(capsys, with_token):
    path = with_token(8675309, False, {})
    before = snapshot(path.parent)
    code, out, err = ai(capsys, path, "bridge", "token", "--name", "desk")
    assert code != 0, out
    assert "Bridge would refuse" in err
    assert snapshot(path.parent) == before
    code, out, _ = ai(capsys, path, "bridge", "list")
    assert code != 0
    assert "REFUSED" in out


@SWITCH
@pytest.mark.parametrize("token", ["8675309", "a-shared-value", "", None], ids=["digits", "text", "empty", "null"])
def test_a_string_or_unset_token_is_taken(with_token, token, allow):
    path = with_token(token, allow, {"desk": OTHER})
    assert loads(path)
    assert auth_refusal(jc.read_config(path)) is None


@SWITCH
@pytest.mark.parametrize("token", [0, False, [], {}], ids=["zero", "false", "empty-list", "empty-mapping"])
def test_a_falsy_non_string_token_is_refused(with_token, token, allow):
    path = with_token(token, allow, {})
    assert not loads(path)
    assert "auth.token" in auth_refusal(jc.read_config(path))


def test_config_without_auth_token_is_taken(tmp_path):
    config = base_config({})
    config["auth"].pop("token", None)
    assert auth_refusal(config) is None
