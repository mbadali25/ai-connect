"""deploy refuses before it deletes or writes anything, never after (CLDDEV-326).

Every tailnet, service and firewall call is a fake: tests/deploy_box.py, tests/fake_tailscale_api.py, or the
remove_box of test_followups_326.py. Each refusal has a must-allow beside it.
"""

# ruff: noqa: F811  (the pytest fixtures imported from the sibling test files)
import argparse
import json
from pathlib import Path

import pytest

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first
from test_auth_peers_rules import GOOD, OTHER, config_tool, make_config, no_real_files, snapshot  # noqa: E501,F401  # pylint: disable=unused-import
from test_followups_326 import remove_box, tool_at  # noqa: F401  # pylint: disable=unused-import
from test_ops_setup import SetupBox, bridge_args, hub  # noqa: F401  # pylint: disable=unused-import
from test_ops_tailnet import DEFAULT_POLICY, PASTED, Box, api, oauth_file, setup  # noqa: F401  # pylint: disable=unused-import

import installer  # noqa: E402
import join_codes as jc  # noqa: E402
from deploy_box import OwnBridge, Phase  # noqa: E402

DIGEST = "ab" * 32
ELSE = "cd" * 32


# ---------------------------------------------------------------- remove: another peer's entry is invalid


def peers(remove_box, entries):
    config = jc.read_config(remove_box.path)
    config["auth"]["peers"] = entries
    jc.write_config(remove_box.path, config)


def remove(remove_box, name, dry_run=False):
    return remove_box.deploy.cmd_remove(argparse.Namespace(name=name, yes=True, dry_run=dry_run))


@pytest.mark.parametrize("dry_run", [False, True], ids=["real", "dry-run"])
def test_remove_still_deletes_a_peer_already_revoked_beside_an_invalid_entry(remove_box, dry_run):
    """Removal is never blocked: after a revoke left the file refused, the node and the token still go."""
    peers(remove_box, {"desk": GOOD, "broken": "not-a-hash"})
    with pytest.raises(SystemExit, match="is removed from the file"):
        installer.revoke_peer("desk", remove_box.path)
    with pytest.raises(remove_box.deploy.Failure, match="not in auth.peers, but the Bridge refuses") as stop:
        remove(remove_box, "desk", dry_run)
    assert remove_box.deleted == ([] if dry_run else ["1"])
    assert remove_box.token.exists() is dry_run and not remove_box.served
    assert ("were removed" in str(stop.value)) is not dry_run


def test_remove_of_a_provisioned_peer_still_revokes_it_beside_an_invalid_entry(remove_box, monkeypatch):
    """Taking trust away is not held back: the node goes and the entry leaves the file, and the run says so."""
    revoke = installer.revoke_peer

    def helper(_command, name):  # the real revoke, which says the file is still refused
        monkeypatch.setattr(config_tool.installer, "revoke_peer", lambda each: revoke(each, remove_box.path))
        return config_tool.cmd_revoke(argparse.Namespace(name=name))

    monkeypatch.setattr(remove_box.deploy, "inspect_config", lambda: config_tool.cmd_inspect(None))
    monkeypatch.setattr(remove_box.deploy, "config_tool", helper)
    peers(remove_box, {"desk": GOOD, "broken": "not-a-hash"})
    with pytest.raises(SystemExit, match="is removed from the file"):
        remove(remove_box, "desk")
    assert remove_box.deleted == ["1"] and "desk" not in jc.read_config(remove_box.path)["auth"]["peers"]


def test_remove_of_the_invalid_entry_itself_repairs_the_config(remove_box):
    peers(remove_box, {"desk": "not-a-hash", "keep": OTHER})
    assert remove(remove_box, "desk") == 0
    assert remove_box.deleted == ["1"] and not remove_box.token.exists() and remove_box.served


def test_remove_of_an_absent_peer_still_cleans_up_over_a_good_config(remove_box):
    peers(remove_box, {"keep": OTHER})
    assert remove(remove_box, "desk") == 0
    assert remove_box.deleted == ["1"] and not remove_box.token.exists()


# ---------------------------------------------------------------- bridge --port 65535


@pytest.mark.parametrize("dry", [["--dry-run"], []], ids=["dry-run", "real"])
def test_a_new_bridge_on_port_65535_writes_nothing(box, dry):
    run = Phase(box, "bridge", "--name", "hub", "--peer", "laptop", "--port", "65535", *dry)
    assert run.res.returncode == 2 and "65535" in run.res.stderr, run.text
    assert run.changed_nothing() and not box.config_file.exists(), run.mutations


def test_a_new_bridge_on_port_65534_is_accepted(box):
    run = Phase(box, "bridge", "--name", "hub", "--port", "65534", "--dry-run")
    assert run.res.returncode == 0, run.text


@pytest.mark.parametrize("tls,allowed", [(None, False), ({"port": 10000}, True), ({"enabled": False}, False),
                                         ({"enabled": False, "port": 0}, True)],
                         ids=["default-tls-port", "tls-port-set", "tls-off-default-port", "tls-off-port-0"])
def test_port_65535_on_an_existing_bridge_depends_on_its_tls_port(box, make_config, tls, allowed):
    config = jc.read_config(make_config({}))
    if tls is not None:
        config["server"]["tls"] = tls
    box.config_file.parent.mkdir(parents=True)
    jc.write_config(box.config_file, config)
    run = Phase(box, "bridge", "--name", "hub", "--port", "65535", "--dry-run")
    assert run.res.returncode == (0 if allowed else 1), run.text
    if not allowed:
        real = Phase(box, "bridge", "--name", "hub", "--port", "65535")
        assert real.res.returncode == 1 and "server.tls.port" in real.res.stderr, real.text
        assert real.changed_nothing(), (real.mutations, real.text)


def test_config_tool_checks_the_port_before_it_writes_a_new_config(tmp_path, monkeypatch, tool_at):
    path = tmp_path / "new" / "config.yaml"
    tool_at(path)
    written = []
    monkeypatch.setattr(config_tool.installer, "write_config", lambda **_k: written.append(True))
    with pytest.raises(SystemExit, match="server.tls.port"):
        config_tool.cmd_bridge(argparse.Namespace(host="127.0.0.1", port=65535, name="hub", unpin=False))
    assert not written and not path.parent.exists()


# ---------------------------------------------------------------- the same peer given twice


def test_a_peer_named_twice_is_provisioned_once(hub):
    with OwnBridge(hub) as own:
        run = Phase(hub, *bridge_args(own, "--peer", "laptop", "--peer", "laptop", "--apply"))
        assert run.res.returncode == 0, run.text
        assert set(hub.config()["auth"]["peers"]) == {"hub", "laptop"}
        setup_run = Phase(hub, *bridge_args(own, "--peer", "laptop", "--peer", "laptop", "--apply"))
        assert setup_run.res.returncode == 0, setup_run.text
        assert setup_run.res.stdout.count("peer 'laptop': its token file is") == 1, setup_run.text


def test_an_enrolment_is_left_to_add_peer_when_the_config_cannot_be_read(tmp_path, monkeypatch):
    """A stale venv: the config may hold the name with this hash already, so --peer alone is no conflict."""
    import sys  # pylint: disable=import-outside-toplevel
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
    import deploy  # pylint: disable=import-outside-toplevel,import-error
    import peer_setup  # pylint: disable=import-outside-toplevel,import-error
    config = tmp_path / "config.yaml"
    monkeypatch.setattr(peer_setup.deploy, "venv_python", lambda: None)
    monkeypatch.setattr(peer_setup.deploy, "CONFIG_FILE", config)
    with pytest.raises(deploy.Failure, match="--peer or --name"):
        peer_setup.check_enrolments([("desk", DIGEST)], ["desk"], "hub")
    config.write_text("auth: {}\n", encoding="utf-8")
    peer_setup.check_enrolments([("desk", DIGEST)], ["desk"], "hub")


# ---------------------------------------------------------------- setup bridge --enrol that cannot work


@pytest.mark.parametrize("more", [
    ["--peer", "desk", "--enrol", f"desk={DIGEST}"],
    ["--enrol", f"hub={DIGEST}"],
    ["--enrol", f"desk={DIGEST}", "--enrol", f"desk={ELSE}"],
    ["--enrol", f"desk={DIGEST}", "--enrol", f"other={DIGEST}"],
], ids=["also-a-peer", "own-name", "two-hashes", "one-hash-twice"])
def test_setup_refuses_an_enrolment_before_the_bridge_is_deployed(hub, more):
    with OwnBridge(hub) as own:
        run = Phase(hub, *bridge_args(own, *more, "--apply"))
        assert run.res.returncode == 2 and "--enrol" in run.res.stderr, run.text
        assert run.changed_nothing() and not hub.config_file.exists(), run.mutations


def test_setup_enrols_and_refuses_another_hash_for_that_name_before_anything(hub):
    with OwnBridge(hub) as own:
        args = bridge_args(own, "--peer", "laptop", "--enrol", f"desk={DIGEST}", "--apply")
        first = Phase(hub, *args)
        assert first.res.returncode == 0, first.text
        again = Phase(hub, *args)
        assert again.res.returncode == 0, again.text
        other = Phase(hub, *bridge_args(own, "--peer", "tablet", "--enrol", f"desk={ELSE}", "--apply"))
        assert other.res.returncode == 2 and "another token" in other.res.stderr, other.text
        assert other.changed_nothing(), other.mutations


# ---------------------------------------------------------------- a pinned join from an invite for port 65535


def test_a_pin_on_port_65535_needs_a_port_of_its_own():
    import sys  # pylint: disable=import-outside-toplevel
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy"))
    import deploy  # pylint: disable=import-outside-toplevel,import-error
    pin = "a" * 64
    with pytest.raises(deploy.Failure, match="--port"):
        deploy.client_endpoint({}, "127.0.0.1", None, default_port=65535, fingerprint=pin)
    assert deploy.client_endpoint({}, "127.0.0.1", 65535, fingerprint=pin)[2] == 65535
    assert deploy.client_endpoint({}, "127.0.0.1", None, default_port=65534, fingerprint=pin)[2] == 65535
    assert deploy.client_endpoint({}, "127.0.0.1", None, default_port=65535, plain=True)[2] == 65535


# ---------------------------------------------------------------- tailnet-setup: the policy is replaced last


def refused_before_the_policy(api, run):
    assert run.res.returncode == 1, run.text
    assert api.writes() == [] and api.policy == DEFAULT_POLICY, api.writes()


def test_a_stored_client_that_is_refused_leaves_the_policy(box, api):
    Path(box.env["FAKE_KEYRING_FILE"]).write_text(json.dumps({
        "ai-connect-tailscale/oauth_client_id": "kOLD", "ai-connect-tailscale/oauth_client_secret": "s" * 20}),
        encoding="utf-8")
    refused_before_the_policy(api, setup(box, api, "--apply"))


def test_an_unreadable_oauth_file_leaves_the_policy(box, api):
    oauth_file(box).parent.mkdir(parents=True)
    oauth_file(box).write_text("{not json", encoding="utf-8")
    refused_before_the_policy(api, setup(box, api, "--apply", FAKE_KEYRING_MODE="absent"))


def test_a_preview_over_an_unreadable_oauth_file_still_shows_the_policy_diff(box, api):
    oauth_file(box).parent.mkdir(parents=True)
    oauth_file(box).write_text("{not json", encoding="utf-8")
    run = setup(box, api, FAKE_KEYRING_MODE="absent")
    assert '+\t\t"tag:bridge":' in run.out, run.text
    assert run.res.returncode == 1 and api.writes() == [], run.text


def test_a_device_name_that_matches_nothing_leaves_the_policy(box, api):
    refused_before_the_policy(api, setup(box, api, "--apply", "--device", "nobody"))
    assert setup(box, api, "--apply", "--device", "hub").res.returncode == 0 and api.policy == PASTED
