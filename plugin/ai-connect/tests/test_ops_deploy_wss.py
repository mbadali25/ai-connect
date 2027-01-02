"""CLDDEV-272 step 3: `deploy bridge` / `peer` / `join` / `invite` and `setup peer` write wss://.

A new machine is never put on plain ws:// without asking. Against fakes only (tests/deploy_box.py):
must-allow and must-refuse cases.
"""
import base64
import json
import subprocess
from pathlib import Path

import pytest
import yaml

import bridge_tls
from deploy_box import AUTH_KEY, DEPLOY_DIR, PEER_TOKEN, PLUGIN, OwnBridge, Phase, leaks, output
from fake_tailscale_api import AUTH_KEY_MINTED, CLIENT_ID, CLIENT_SECRET, FakeTailscaleAPI
from test_ops_deploy import Recorder, pinned_config, rerun_peer, run_script, venv_python_of

PIN = "ab" * 32


def invite_code(port: int, **extra) -> str:
    raw = json.dumps({"v": 1, "name": "laptop", "bridge": "127.0.0.1", "port": port, "key": AUTH_KEY_MINTED,
                      **extra}).encode()
    return "aic1." + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode(code: str) -> dict:
    body = code.strip().removeprefix("aic1.")
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


def files_for(box, tmp_path: Path) -> tuple[Path, Path]:
    """This machine's own token (join reads it) and a token file (peer reads it), both the known one."""
    own = box.config_file.parent / "own-peer.token"
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text(PEER_TOKEN, encoding="utf-8")
    token_file = tmp_path / "laptop.token"
    token_file.write_text(PEER_TOKEN, encoding="utf-8")
    return own, token_file


def run_verb(box, venv, tmp_path, verb: str, *extra: str, dry: bool = False, key_file: Path | None = None):
    """One of the three ways a peer is set up. dry: its plan."""
    _own, token_file = files_for(box, tmp_path)
    named = ["--name", "laptop", "--bridge", "127.0.0.1"]
    if verb == "setup":
        res = run_script(box, venv_python_of(venv), "peer_setup.py", "peer", *named, *extra,
                         *([] if dry else ["--apply"]))
    else:
        args = [verb, *named, *extra]
        if verb == "peer":
            args += ["--token-file", str(token_file)]
            args += ["--auth-key-file", str(key_file)] if key_file else []
        res = box.deploy(*args, *(["--dry-run"] if dry else []))
    assert not leaks(PEER_TOKEN, output(res)), "a secret leaked"
    return res


def example_config() -> dict:
    return yaml.safe_load((PLUGIN / "config.yaml.example").read_text(encoding="utf-8"))


def write_config(box, config: dict) -> None:
    box.config_file.parent.mkdir(parents=True, exist_ok=True)
    box.config_file.write_text(yaml.safe_dump(config), encoding="utf-8")


def untouched(box, before: bytes | None) -> bool:
    return (box.config_file.read_bytes() if box.config_file.exists() else None) == before


def nothing_happened(box) -> None:
    """No `tailscale up`, and nothing registered with Claude Code."""
    assert not [c for c in box.calls() if c[:2] == ["tailscale", "up"] or c[0] == "claude"], box.calls()


# ---------------------------------------------------------------- a new Bridge


def test_a_new_bridges_own_peer_is_pinned_on_wss_and_a_rerun_changes_nothing(box):
    with OwnBridge(box) as own:
        dry = Phase(box, *own.args, "--dry-run")
        first = Phase(box, *own.args)
        before = box.config_file.read_bytes()
        second = Phase(box, *own.args)
    assert dry.res.returncode == 0 and "wss://" in dry.out and dry.changed_nothing(), dry.text
    assert first.res.returncode == 0, first.text
    assert box.config()["server"]["tls"] == {"required": True}  # no plain ws:// listener (0.3.1)
    client = box.config()["client"]
    info = bridge_tls.load(box.config_file.parent)
    assert client["bridge_url"] == f"wss://127.0.0.1:{own.server.port + 1}"  # --port P: the URL is on P + 1
    assert client["bridge_fingerprint"] == info.fingerprint
    assert f"wss://127.0.0.1:{own.server.port + 1} accepted" in first.out
    assert second.res.returncode == 0 and box.config_file.read_bytes() == before, second.text
    # The printed peer command carries what a new peer needs
    line = next(line for line in first.out.splitlines() if "deploy peer --name <peer>" in line)
    assert f"--fingerprint {info.fingerprint} --port {own.server.port + 1} " in line


def test_a_new_bridge_with_unpin_keeps_ws(box):
    with OwnBridge(box) as own:
        res = box.deploy(*own.args, "--unpin")
    assert res.returncode == 0, output(res)
    client = box.config()["client"]
    assert not (box.config()["server"].get("tls") or {}).get("required")  # the listener its own peer is on
    assert client["bridge_url"] == f"ws://127.0.0.1:{own.server.port}" and "bridge_fingerprint" not in client
    assert f"ai-connect pin {bridge_tls.load(box.config_file.parent).fingerprint}" in res.stdout


def test_unpin_is_refused_on_a_bridge_that_requires_tls(box):
    with OwnBridge(box) as own:
        assert box.deploy(*own.args).returncode == 0
        before = box.config_file.read_bytes()
        refused = [box.deploy(*own.args, "--unpin", *more) for more in ((), ("--dry-run",))]
        assert untouched(box, before)
        config = box.config()
        config["server"]["tls"] = {"required": False}  # what `bridge tls allow-plain` leaves
        write_config(box, config)
        allowed = box.deploy(*own.args, "--unpin")
    for res in refused:
        assert res.returncode != 0 and "allow-plain" in output(res), output(res)
    assert allowed.returncode == 0, output(allowed)
    assert box.config()["client"]["bridge_url"] == f"ws://127.0.0.1:{own.server.port}"


@pytest.mark.parametrize("verb", ["peer", "join"])
def test_peer_and_join_unpin_are_refused_on_a_bridge_that_requires_tls(box, tmp_path, verb):
    with OwnBridge(box) as own:
        assert box.deploy(*own.args).returncode == 0
        before = box.config_file.read_bytes()
        refused = [rerun_peer(box, tmp_path, "--unpin", "--port", str(own.server.port), *more, verb=verb)
                   for more in ((), ("--dry-run",))]
        assert untouched(box, before)
    for res in refused:
        assert res.returncode != 0 and "allow-plain" in output(res), output(res)
        assert f"would: write {box.config_file}" not in res.stdout


def tls_required_config(box, url: str, fingerprint: str = "") -> None:
    """server.tls.required true beside this client: a Bridge machine, or an old Bridge host after a move."""
    config = example_config()
    config["server"]["tls"] = {"required": True}
    config["client"].update(name="laptop", token=PEER_TOKEN, bridge_url=url)
    if fingerprint:
        config["client"]["bridge_fingerprint"] = fingerprint
    write_config(box, config)


@pytest.mark.parametrize("dry", [False, True], ids=["apply", "dry-run"])
@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_an_unpinned_machine_still_writes_ws_beside_a_local_tls_required(box, venv, tmp_path, verb, dry):
    """No pin is taken off and nobody asked for --unpin: nothing to refuse."""
    with Recorder() as plain:
        tls_required_config(box, "ws://127.0.0.1:9")
        before = box.config_file.read_bytes()
        if verb == "setup":
            res = run_script(box, venv_python_of(venv), "peer_setup.py", "peer", "--name", "laptop",
                             "--bridge", "127.0.0.1", "--port", str(plain.port), *([] if dry else ["--apply"]))
        else:
            res = run_verb(box, venv, tmp_path, verb, "--port", str(plain.port), dry=dry)
    assert res.returncode == 0, output(res)
    if dry:
        assert untouched(box, before)
    else:
        assert box.config()["client"]["bridge_url"] == f"ws://127.0.0.1:{plain.port}"


@pytest.mark.parametrize("dry", [False, True], ids=["apply", "dry-run"])
@pytest.mark.parametrize("verb", ["peer", "join"])
def test_unpin_beside_a_local_tls_required_is_refused_before_the_key_is_used(box, venv, tmp_path, verb, dry):
    tls_required_config(box, "wss://127.0.0.1:10000", PIN)
    before = box.config_file.read_bytes()
    box.set(ts_backend="Stopped", ts_ip="")
    key_file = tmp_path / "laptop.key"
    key_file.write_text(AUTH_KEY, encoding="utf-8")
    box.clear_log()
    res = run_verb(box, venv, tmp_path, verb, "--unpin", dry=dry, key_file=key_file)
    assert res.returncode == 2 and "allow-plain" in res.stderr and "restart" in res.stderr, output(res)
    assert untouched(box, before) and key_file.exists()
    nothing_happened(box)


@pytest.mark.parametrize("pin", [PIN, ""], ids=["pinned", "unpinned"])
def test_config_tool_client_plain_refuses_only_to_take_a_pin_off(box, venv, pin):
    """--plain is what deploy passes with no pin of its own: a pin made meanwhile is not dropped into a lockout."""
    tls_required_config(box, "wss://127.0.0.1:10000" if pin else "ws://127.0.0.1:9", pin)
    before = box.config_file.read_bytes()
    res = run_script(box, venv_python_of(venv), "config_tool.py", "client", "--name", "laptop", "--bridge",
                     "127.0.0.1", "--port", "9999", "--plain", extra_env={"AI_CONNECT_PEER_TOKEN": PEER_TOKEN})
    if pin:
        assert res.returncode != 0 and "allow-plain" in output(res) and "restart" in output(res), output(res)
        assert untouched(box, before)
    else:
        assert res.returncode == 0, output(res)
        assert box.config()["client"]["bridge_url"] == "ws://127.0.0.1:9999"


def test_an_existing_bridge_config_is_not_given_the_key_by_a_rerun(box):
    with OwnBridge(box) as own:
        assert box.deploy(*own.args).returncode == 0
        config = box.config()
        del config["server"]["tls"]  # as a Bridge set up before 0.3.1 has it
        write_config(box, config)
        before = box.config_file.read_bytes()
        res = box.deploy(*own.args)
    assert res.returncode == 0, output(res)
    assert untouched(box, before) and "tls" not in box.config()["server"]


@pytest.mark.parametrize("tls,expected", [({"port": 23456}, "wss://127.0.0.1:23456"),
                                          ({"enabled": False}, "ws://127.0.0.1:12000")],
                         ids=["explicit-tls-port", "tls-disabled"])
def test_config_tool_bridge_follows_the_templates_tls_settings(box, venv, tls, expected):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import config_tool as c\n"
            "made = c.installer._example\n"
            "def example():\n"
            "    config = made(); config['server']['tls'] = " + repr(tls) + "; return config\n"
            "c.installer._example = example\n"
            "sys.argv = ['config_tool', 'bridge', '--host', '127.0.0.1', '--port', '12000', '--name', 'hub']\n"
            "sys.exit(c.main())\n")
    res = subprocess.run([venv_python_of(venv), "-c", code, str(DEPLOY_DIR)], capture_output=True, text=True,
                         check=False, env=box.env, stdin=subprocess.DEVNULL, timeout=120)
    assert res.returncode == 0, output(res)
    assert box.config()["client"]["bridge_url"] == expected
    assert ("bridge_fingerprint" in box.config()["client"]) == expected.startswith("wss")


# ---------------------------------------------------------------- what counts as a new machine


@pytest.mark.parametrize("change,new", [
    ({}, True),
    # ws://127.0.0.1:9999 is what the example held up to 0.2.60: copies of it exist
    ({"bridge_url": "ws://127.0.0.1:9999"}, True),
    ({"bridge_url": "ws://127.0.0.1:9999", "token": PEER_TOKEN}, False),
    ({"bridge_url": "ws://10.0.0.1:9999"}, False),
    ({"token": PEER_TOKEN}, True),  # no URL: no Bridge chosen
    (None, True),
], ids=["example", "old-example", "real-token", "real-url", "no-url", "no-client"])
def test_inspect_says_whether_the_client_is_new(box, venv, change, new):
    config = example_config()
    if change is None:
        del config["client"]
    else:
        config["client"].update(change)
    write_config(box, config)
    res = run_script(box, venv_python_of(venv), "config_tool.py", "inspect")
    facts = json.loads(res.stdout.strip().splitlines()[-1])
    assert facts["client_new"] is new and facts["cert_fingerprint"] == ""


def test_inspect_does_not_fail_on_a_certificate_it_cannot_read(box, venv):
    write_config(box, example_config())
    (box.config_file.parent / "tls").mkdir()
    (box.config_file.parent / "tls" / "bridge-cert.pem").write_text("junk", encoding="ascii")
    res = run_script(box, venv_python_of(venv), "config_tool.py", "inspect")
    assert res.returncode == 0 and json.loads(res.stdout.strip().splitlines()[-1])["cert_fingerprint"] == ""


# ---------------------------------------------------------------- must allow


@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_a_new_machine_with_a_fingerprint_is_on_wss(box, venv, tmp_path, verb):
    with Recorder(tmp_path / "cert") as server:
        res = run_verb(box, venv, tmp_path, verb, "--fingerprint", server.fingerprint, "--port", str(server.port))
    assert res.returncode == 0, output(res)
    client = box.config()["client"]
    assert (client["bridge_url"], client["bridge_fingerprint"]) == (f"wss://127.0.0.1:{server.port}",
                                                                    server.fingerprint)
    assert "WARNING: ws" not in res.stdout and "is plain ws://" not in res.stdout


@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_a_new_machine_with_plain_is_on_ws_with_a_warning(box, venv, tmp_path, verb):
    with Recorder() as plain:
        res = run_verb(box, venv, tmp_path, verb, "--plain", "--port", str(plain.port))
    assert res.returncode == 0, output(res)
    assert box.config()["client"]["bridge_url"] == f"ws://127.0.0.1:{plain.port}"
    assert "is plain ws://" in res.stdout and "ai-connect pin" in res.stdout


@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_an_existing_unpinned_machine_stays_on_ws_with_a_warning(box, venv, tmp_path, verb):
    with Recorder() as plain:
        config = example_config()
        config["client"].update(name="laptop", token=PEER_TOKEN, bridge_url=f"ws://127.0.0.1:{plain.port}")
        write_config(box, config)
        if verb == "setup":  # the token is the Bridge's: no own token here
            res = run_script(box, venv_python_of(venv), "peer_setup.py", "peer", "--name", "laptop",
                             "--bridge", "127.0.0.1", "--port", str(plain.port), "--apply")
        else:
            res = run_verb(box, venv, tmp_path, verb, "--port", str(plain.port))
    assert res.returncode == 0, output(res)
    assert box.config()["client"]["bridge_url"] == f"ws://127.0.0.1:{plain.port}"
    assert "is plain ws://" in res.stdout and "ai-connect pin" in res.stdout


def test_join_with_an_invite_that_carries_a_fingerprint_pins_its_tls_port(box, tmp_path):
    files_for(box, tmp_path)
    invite = tmp_path / "laptop.invite"
    with Recorder(tmp_path / "cert") as server:
        invite.write_text(invite_code(9, fingerprint=server.fingerprint, tls_port=server.port), encoding="utf-8")
        res = box.deploy("join", "--invite-file", str(invite))
    assert res.returncode == 0, output(res)
    client = box.config()["client"]
    assert (client["bridge_url"], client["bridge_fingerprint"]) == (f"wss://127.0.0.1:{server.port}",
                                                                    server.fingerprint)


def test_join_with_an_old_invite_and_a_fingerprint_is_on_wss(box, tmp_path):
    files_for(box, tmp_path)
    invite = tmp_path / "laptop.invite"
    with Recorder(tmp_path / "cert") as server:
        invite.write_text(invite_code(server.port - 1), encoding="utf-8")  # the plain port: wss is + 1
        res = box.deploy("join", "--invite-file", str(invite), "--fingerprint", server.fingerprint)
    assert res.returncode == 0, output(res)
    assert box.config()["client"]["bridge_url"] == f"wss://127.0.0.1:{server.port}"


@pytest.mark.parametrize("serving", [True, False, None],
                         ids=["bridge", "leftover-tls-on-a-peer", "leftover-tls-on-an-installer-client"])
def test_deploy_invite_carries_the_pin_only_on_a_bridge(box, serving):
    api = FakeTailscaleAPI()
    api.clients[CLIENT_ID] = CLIENT_SECRET
    oauth = Path(box.env["AI_CONNECT_OAUTH_FILE"])
    oauth.parent.mkdir(parents=True, exist_ok=True)
    oauth.write_text(json.dumps({"oauth_client_id": CLIENT_ID, "oauth_client_secret": CLIENT_SECRET}),
                     encoding="utf-8")
    box.env["TS_API_BASE"] = api.base
    try:
        if serving:
            with OwnBridge(box) as own:
                assert box.deploy(*own.args).returncode == 0
        else:
            client = {"name": "hub", "token": PEER_TOKEN, "bridge_url": "ws://10.0.0.1:9999"}
            config = {"client": client}
            if serving is None:  # what `installer.py` writes on a client: the whole template, server: and all
                config = example_config()
                config["client"].update(client)
            write_config(box, config)
            bridge_tls.generate(box.config_file.parent)
        res = box.deploy("invite", "--name", "laptop", "--bridge", "127.0.0.1")
    finally:
        api.close()
    assert res.returncode == 0, output(res)
    fields = decode(next(line for line in res.stdout.splitlines() if line.strip().startswith("aic1.")))
    # What 0.2.57 reads is all there and unchanged; the two new keys are extra
    assert (fields["v"], fields["name"], fields["key"]) == (1, "laptop", AUTH_KEY_MINTED)
    if serving:
        assert fields["fingerprint"] == bridge_tls.load(box.config_file.parent).fingerprint
        assert fields["tls_port"] == fields["port"] + 1
    else:
        assert "fingerprint" not in fields and "tls_port" not in fields
        assert "no certificate fingerprint" in res.stdout


# ---------------------------------------------------------------- must refuse


@pytest.mark.parametrize("dry", [False, True], ids=["apply", "dry-run"])
@pytest.mark.parametrize("option", [[], ["--unpin"]], ids=["nothing", "unpin"])
@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
@pytest.mark.parametrize("start", ["no-config", "example-config"])
def test_a_new_machine_is_refused_without_a_transport(box, venv, tmp_path, start, verb, option, dry):
    if verb == "setup" and option:
        pytest.skip("setup peer has no --unpin")
    if start == "example-config":
        write_config(box, example_config())
    before = box.config_file.read_bytes() if box.config_file.exists() else None
    box.set(ts_backend="Stopped", ts_ip="")
    key_file = tmp_path / "laptop.key"
    key_file.write_text(AUTH_KEY, encoding="utf-8")
    box.clear_log()
    with Recorder() as plain:
        extra = [*option, "--port", str(plain.port)]
        if verb != "setup":
            extra += ["--register-mcp"]
        res = run_verb(box, venv, tmp_path, verb, *extra, dry=dry, key_file=key_file)
    assert res.returncode == 2, output(res)
    assert "--plain" in res.stderr and "--fingerprint" in res.stderr and "join code" in res.stderr
    assert untouched(box, before) and key_file.exists() and plain.seen == []
    nothing_happened(box)


@pytest.mark.parametrize("option", [[], ["--plain"], ["--fingerprint", PIN]], ids=["nothing", "plain", "fingerprint"])
@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_a_legacy_bridge_section_is_refused_before_the_key_is_used(box, venv, tmp_path, verb, option):
    """The client step needs client:, so a pre-2.3 config fails there: after the one-off key was used."""
    write_config(box, {"bridge": {"host": "127.0.0.1", "port": 9999, "token": PEER_TOKEN},
                       "peer": {"name": "laptop"}})
    before = box.config_file.read_bytes()
    box.set(ts_backend="Stopped", ts_ip="")
    key_file = tmp_path / "laptop.key"
    key_file.write_text(AUTH_KEY, encoding="utf-8")
    box.clear_log()
    res = run_verb(box, venv, tmp_path, verb, *option, key_file=key_file)
    assert res.returncode == 2, output(res)
    assert "bridge: section" in res.stderr and "client:" in res.stderr and PEER_TOKEN not in output(res)
    assert untouched(box, before) and key_file.exists()
    nothing_happened(box)


@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_plain_and_a_fingerprint_are_a_usage_error(box, venv, tmp_path, verb):
    res = run_verb(box, venv, tmp_path, verb, "--plain", "--fingerprint", PIN)
    assert res.returncode == 2 and not box.config_file.exists(), output(res)


@pytest.mark.parametrize("fingerprint", [PIN, ""], ids=["pinned", "half-pin"])
@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_plain_is_refused_beside_a_pin(box, venv, tmp_path, verb, fingerprint):
    with Recorder() as plain:
        pinned_config(box, f"wss://127.0.0.1:{plain.port}", fingerprint)
        before = box.config_file.read_bytes()
        res = run_verb(box, venv, tmp_path, verb, "--plain")
    assert res.returncode != 0 and "--plain" in res.stderr, output(res)
    assert untouched(box, before) and plain.seen == []


@pytest.mark.parametrize("case", ["plain", "unpin", "held-pin", "tls-port-alone", "bad-fingerprint"])
def test_join_refuses_an_invite_it_cannot_honour(box, tmp_path, case):
    files_for(box, tmp_path)
    extra = {"plain": ["--plain"], "unpin": ["--unpin"]}
    fields = {"fingerprint": PIN, "tls_port": 9}
    if case == "tls-port-alone":
        fields = {"tls_port": 9}
    elif case == "bad-fingerprint":
        fields["fingerprint"] = "nonsense"
    if case == "held-pin":
        pinned_config(box, "wss://127.0.0.1:9", "cd" * 32)
    before = box.config_file.read_bytes() if box.config_file.exists() else None
    box.set(ts_backend="Stopped", ts_ip="")
    invite = tmp_path / "laptop.invite"
    code = invite_code(9, **fields)
    invite.write_text(code, encoding="utf-8")
    box.clear_log()
    res = box.deploy("join", "--invite-file", str(invite), *extra.get(case, []))
    assert res.returncode == 2, output(res)
    assert code[5:] not in output(res) and AUTH_KEY_MINTED not in output(res)
    assert invite.exists() and untouched(box, before)
    nothing_happened(box)


@pytest.mark.parametrize("verb", ["peer", "join", "setup"])
def test_a_fingerprint_never_falls_back_to_ws(box, venv, tmp_path, verb):
    with Recorder() as plain:  # the plain port, given with a pin
        res = run_verb(box, venv, tmp_path, verb, "--fingerprint", PIN, "--port", str(plain.port))
    assert res.returncode == 1 and not box.config_file.exists(), output(res)
    assert plain.seen == [] and "wss:// port" in res.stderr


def test_setup_peer_will_not_repin_a_bridge_made_token_without_the_token_file(box, venv):
    with Recorder() as plain:
        config = example_config()
        config["client"].update(name="laptop", token=PEER_TOKEN, bridge_url=f"ws://127.0.0.1:{plain.port}")
        write_config(box, config)
        before = box.config_file.read_bytes()
        res = run_script(box, venv_python_of(venv), "peer_setup.py", "peer", "--name", "laptop",
                         "--bridge", "127.0.0.1", "--fingerprint", PIN, "--apply")
    assert res.returncode == 2 and "--token-file" in res.stderr, output(res)
    assert box.config_file.read_bytes() == before and plain.seen == []
    assert not (box.config_file.parent / "own-peer.token").exists()


# ---------------------------------------------------------------- review of the first head


def patched_config_tool(box, venv, patch: str, *args: str):
    """config_tool.py in the venv with `patch` applied first (`c` is the module)."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import config_tool as c\n" + patch +
            "\nsys.argv = ['config_tool', *sys.argv[2:]]\nsys.exit(c.main())\n")
    return subprocess.run([venv_python_of(venv), "-c", code, str(DEPLOY_DIR), *args], capture_output=True, text=True,
                          check=False, env=dict(box.env, AI_CONNECT_PEER_TOKEN=PEER_TOKEN), stdin=subprocess.DEVNULL,
                          timeout=120)


def save_fails_after(calls: int) -> str:
    return ("real, n = c.installer._save_config, []\n"
            "def save(*a, **k):\n"
            "    n.append(1)\n"
            f"    if len(n) > {calls}: raise SystemExit('disk full')\n"
            "    real(*a, **k)\n"
            "c.installer._save_config = save\n")


@pytest.mark.parametrize("saves", [0, 1], ids=["first-save-fails", "second-save-fails"])
def test_a_failed_save_never_leaves_a_new_client_with_its_token_on_ws(box, venv, saves):
    res = patched_config_tool(box, venv, save_fails_after(saves), "client", "--name", "laptop", "--bridge",
                              "127.0.0.1", "--port", "12001", "--fingerprint", PIN)
    assert res.returncode != 0 and "disk full" in res.stdout, output(res)
    if saves == 0:
        assert not box.config_file.exists()
    else:
        client = box.config()["client"]
        assert (client["bridge_url"], client.get("bridge_fingerprint")) == ("wss://127.0.0.1:12001", PIN)


def test_a_new_bridge_that_cannot_make_its_certificate_writes_no_config(box, venv):
    """Otherwise the rerun finds an 'existing' machine on ws:// and exits 0."""
    args = ("bridge", "--host", "127.0.0.1", "--port", "12000", "--name", "hub")
    broken = ("import bridge_tls\n"
              "def ensure(*a, **k): raise bridge_tls.TlsError('no certificate today')\n"
              "bridge_tls.ensure = ensure\n")
    res = patched_config_tool(box, venv, broken, *args)
    assert res.returncode != 0 and "no certificate today" in res.stdout, output(res)
    assert not box.config_file.exists()
    again = patched_config_tool(box, venv, "", *args)
    assert again.returncode == 0, output(again)
    assert box.config()["client"]["bridge_url"] == "wss://127.0.0.1:12001"


def test_a_new_bridge_is_on_wss_and_its_own_port_from_the_first_save(box, venv):
    # write_config's saves: the file, then the own peer's token. The one after them fails
    res = patched_config_tool(box, venv, save_fails_after(2), "bridge", "--host", "127.0.0.1", "--port", "12000",
                              "--name", "hub")
    assert res.returncode != 0, output(res)
    config = box.config()
    assert (config["server"]["port"], config["client"]["bridge_url"]) == (12000, "wss://127.0.0.1:12001")


def test_a_rerun_on_ws_says_to_pin_even_with_a_certificate_it_cannot_read(box):
    with OwnBridge(box) as own:
        assert box.deploy(*own.args, "--unpin").returncode == 0
        (box.config_file.parent / "tls" / "bridge-cert.pem").write_text("junk", encoding="ascii")
        res = box.deploy(*own.args)
    assert res.returncode == 0, output(res)
    assert "plain ws://. Pin it: ai-connect pin <fingerprint>" in res.stdout, res.stdout


def test_join_takes_a_fingerprint_that_corrects_the_invites(box, tmp_path):
    files_for(box, tmp_path)
    invite = tmp_path / "laptop.invite"
    with Recorder(tmp_path / "cert") as server:
        invite.write_text(invite_code(9, fingerprint=PIN, tls_port=server.port), encoding="utf-8")
        res = box.deploy("join", "--invite-file", str(invite), "--fingerprint", server.fingerprint)
    assert res.returncode == 0, output(res)
    assert box.config()["client"]["bridge_fingerprint"] == server.fingerprint
    assert "differs from the one this invite carries" in res.stdout


def colons(fingerprint: str) -> str:
    return ":".join(fingerprint[i:i + 2] for i in range(0, 64, 2)).upper()


@pytest.mark.parametrize("verb", ["join-invite", "setup"])
def test_a_stored_pin_in_colon_form_is_the_same_pin(box, venv, tmp_path, verb):
    with Recorder(tmp_path / "cert") as server:
        pinned_config(box, f"wss://127.0.0.1:{server.port}", colons(server.fingerprint))
        if verb == "setup":
            res = run_script(box, venv_python_of(venv), "peer_setup.py", "peer", "--name", "laptop", "--bridge",
                             "127.0.0.1", "--fingerprint", server.fingerprint, "--apply")
        else:
            files_for(box, tmp_path)
            invite = tmp_path / "laptop.invite"
            invite.write_text(invite_code(9, fingerprint=server.fingerprint, tls_port=server.port), encoding="utf-8")
            res = box.deploy("join", "--invite-file", str(invite))
    assert res.returncode == 0, output(res)
