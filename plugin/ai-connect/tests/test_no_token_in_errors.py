"""No refusal or listing prints an auth.peers key that could be a token (CLDDEV-326).

In a mapping written backwards (`token: name`) the key is the secret. Must-refuse: such a key in no
message or listing, whatever the token's shape. Must-allow: the refusal still says which entry, and a key
that is plainly a peer's name is still named.
"""

# ruff: noqa: F811  (the pytest fixtures imported from the sibling test files)
import hashlib

import pytest

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
from test_auth_peers_rules import GOOD, OTHER, ai, deploy, make_config, no_real_files  # noqa: F401

import installer  # noqa: E402
import join_codes as jc  # noqa: E402
from config_loader import auth_refusal, bridge_endpoint, config_refusal  # noqa: E402

# Made up: the tools' 64 hex digits, a hand-made URL-safe token, and a short hand-made one
TOKENS = ["deadbeef" * 8, "Zq3vKp9_wLmT2xRb7NcYd4HsGj8FaUe1-oPiQkMnBvC", "horse-battery-staple"]
# A key that looks like a token however good its value is (the value check cannot hide it)
HEXY = "deadbeef" * 8


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def refusal(auth):
    why = auth_refusal({"auth": auth})
    assert why
    return why


@pytest.mark.parametrize("token", TOKENS, ids=["hex", "urlsafe", "words"])
def test_a_backwards_mapping_names_the_entry_and_not_the_key(token):
    why = refusal({"peers": {"desk": sha("desk"), token: "laptop"}})
    assert "entry 2 of auth.peers is not a SHA-256 hex digest" in why
    assert token not in why and token[:12] not in why


@pytest.mark.parametrize("peers, expected", [
    ({f"user:{HEXY}": sha("x")}, "entry 1 of auth.peers has a reserved name"),
    ({"desk": sha("one"), HEXY: sha("one")}, "peer 'desk' and entry 2 of auth.peers"),
    ({"not a name " + HEXY: sha("one"), "desk": sha("one")}, "entry 1 of auth.peers and peer 'desk'"),
    ({HEXY: "a" * 63}, "entry 1 of auth.peers is not"),
], ids=["reserved", "same-token", "in-a-longer-key", "bad-digest"])
def test_a_key_that_could_be_a_token_is_never_quoted(peers, expected):
    why = refusal({"peers": peers})
    assert expected in why, why
    assert HEXY[:12] not in why


@pytest.mark.parametrize("auth, expected", [
    ({"peers": {"typo": "a" * 63}}, ["peer 'typo' is not a SHA-256 hex digest"]),
    ({"peers": {"Bridge": GOOD}}, ["peer 'Bridge' has a reserved name"]),
    ({"peers": {"laptop": GOOD, "Host:Alice": GOOD.upper()}}, ["same token", "peer 'laptop'", "peer 'Host:Alice'"]),
    ({"peers": {"laptop": GOOD}, "user_token_sha256": GOOD}, ["peer 'laptop'", "the user token"]),
    ({"observer_token_sha256": GOOD, "user_token_sha256": GOOD}, ["the observer token", "the user token"]),
    ({"peers": {"laptop": sha("shared-value")}, "token": "shared-value", "allow_shared_token": True},
     ["peer 'laptop'", "the shared token"]),
], ids=["typo", "reserved", "two-peers", "peer-and-user", "two-roles", "shared"])
def test_a_plain_name_and_every_holder_are_still_named(auth, expected):
    why = refusal(auth)
    assert all(part in why for part in expected), why
    assert GOOD not in why.lower() and "shared-value" not in why


@pytest.mark.parametrize("token", TOKENS, ids=["hex", "urlsafe", "words"])
def test_commands_print_no_key_of_a_backwards_mapping(capsys, make_config, token):
    path = make_config({"desk": GOOD, token: "laptop"})
    said = []
    for argv in (["bridge", "list"], ["status", "--offline"], ["bridge", "token", "--name", "new"],
                 ["bridge", "revoke", "--name", "desk"]):
        code, out, err = ai(capsys, path, *argv)
        assert code != 0, out
        said.append(out + err)
    with pytest.raises(SystemExit) as refused:
        installer.check_auth(path)
    said.append(str(refused.value.code))
    said.append(config_refusal({"server": {"port": 1}, "auth": {"peers": {token: "laptop"}}}))
    assert not [text for text in said if token[:12] in text], said


def test_bridge_list_marks_a_hidden_entry_by_its_place_in_the_file(capsys, make_config):
    # Sorted, the token comes first; its place in the file is what has to be said
    path = make_config({"desk": GOOD, TOKENS[1]: "laptop", "good": OTHER})
    code, out, _ = ai(capsys, path, "bridge", "list")
    assert code != 0 and TOKENS[1] not in out
    hidden = [line for line in out.splitlines() if line.startswith("  (entry 2 of auth.peers")]
    assert len(hidden) == 1 and "REFUSED: auth.peers: entry 2 of auth.peers" in hidden[0], out
    assert "  desk\n" in out and "  good\n" in out


@pytest.mark.parametrize("token", TOKENS, ids=["hex", "urlsafe", "words"])
def test_deploy_list_prints_no_key_of_a_backwards_mapping(capsys, monkeypatch, token):
    monkeypatch.setattr(deploy.tsadmin, "access_token", lambda: "t")
    monkeypatch.setattr(deploy.tsadmin, "list_devices", lambda _t: [])
    monkeypatch.setattr(deploy, "reported_facts", lambda: {
        "exists": True, "host": "127.0.0.1", "serves": True, "name": "own", "auth_refusal": "bad",
        "peers": sorted([token, "desk"]), "peer_sha256": {"desk": GOOD, token: "laptop"}})
    deploy.cmd_list(None)
    out = capsys.readouterr().out
    assert token[:12] not in out
    assert "(auth.peers entry 2)" in out and "desk " in out


def test_a_token_put_in_bridge_fingerprint_is_not_quoted():
    with pytest.raises(ValueError) as refused:
        bridge_endpoint({"bridge_url": "wss://127.0.0.1:9999", "bridge_fingerprint": TOKENS[1]})
    assert "client.bridge_fingerprint" in str(refused.value)
    assert TOKENS[1][:12] not in str(refused.value)


# A hand-made secret that passes every shape check: the key, and also a token configured elsewhere
USED_AS_TOKEN = ["horse-battery-staple", "Host:horse-secret"]


@pytest.mark.parametrize("secret", USED_AS_TOKEN, ids=["words", "colon"])
@pytest.mark.parametrize("elsewhere", ["peer", "user", "observer", "shared"])
def test_a_key_that_is_also_a_configured_token_is_never_quoted(capsys, make_config, secret, elsewhere):
    auth = {"peers": {secret: GOOD, "twin": GOOD}}  # refused: one token twice, and the key would be a holder
    if elsewhere == "peer":
        auth["peers"]["desk"] = sha(secret)
    elif elsewhere == "shared":
        auth["token"] = secret
    else:
        auth[f"{elsewhere}_token_sha256"] = sha(secret).upper()
    why = refusal(auth)
    assert "entry 1 of auth.peers and peer 'twin'" in why, why
    assert secret not in why
    path = make_config({})
    config = jc.read_config(path)
    config["auth"] = auth
    jc.write_config(path, config)
    code, out, err = ai(capsys, path, "bridge", "list")
    assert code != 0 and secret not in out + err, out + err
    assert "(entry 1 of auth.peers: name not shown)" in out


@pytest.mark.parametrize("secret", USED_AS_TOKEN, ids=["words", "colon"])
@pytest.mark.parametrize("where", ["peer_sha256", "role_sha256"])
def test_deploy_list_hides_a_key_that_is_also_a_configured_token(capsys, monkeypatch, secret, where):
    facts = {"exists": True, "host": "127.0.0.1", "serves": True, "name": "own", "auth_refusal": "bad",
             "peers": [secret], "peer_sha256": {secret: GOOD}, "role_sha256": []}
    if where == "peer_sha256":
        facts["peer_sha256"]["desk"] = sha(secret)
    else:
        facts["role_sha256"] = [sha(secret)]
    monkeypatch.setattr(deploy.tsadmin, "access_token", lambda: "t")
    monkeypatch.setattr(deploy.tsadmin, "list_devices", lambda _t: [])
    monkeypatch.setattr(deploy, "reported_facts", lambda: facts)
    deploy.cmd_list(None)
    out = capsys.readouterr().out
    assert secret not in out and "(auth.peers entry 1)" in out
