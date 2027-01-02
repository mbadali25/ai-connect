"""The other config writers choose a transport (CLDDEV-272 step 4): installer.py config --client, `ai-connect
join`, config.yaml.example and the install scripts' options.

Must-refuse: a new machine written without --fingerprint or --plain, a pinned one put back on ws://, a pin
rewritten by a rerun; each exits non-zero with the file absent or unchanged, no socket opened, no code redeemed
and no token file read. Must-allow: wss:// with the pin, ws:// when asked, an existing machine kept as it is.
"""

import http.client
import os
import shutil
import socket
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

import test_server_harness  # noqa: F401  # pylint: disable=unused-import  # puts the repo root on sys.path first

import installer  # noqa: E402
import join_codes as jc  # noqa: E402
import test_ops_cli  # noqa: E402
from test_ops_cli import LiveBridge, ai, code_in  # noqa: E402

bridge_config = test_ops_cli.bridge_config  # its fixture
PLUGIN = Path(__file__).resolve().parents[1]
PIN, OTHER_PIN = "ab" * 32, "cd" * 32
TOKEN = "f" * 64
OLD_EXAMPLE_URL = "ws://127.0.0.1:9999"  # what the example held up to 0.2.60: copies of it exist


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(installer, "CLAUDE_SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(installer, "CONFIG_PATH", tmp_path / "laptop" / "config.yaml")


@pytest.fixture
def path(tmp_path):
    return tmp_path / "laptop" / "config.yaml"


@pytest.fixture
def no_sockets(monkeypatch):
    def refuse(*_args, **_kwargs):
        raise AssertionError("a socket was opened")
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(http.client.HTTPConnection, "connect", refuse)
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", refuse)


def terminal(monkeypatch, is_tty: bool):
    monkeypatch.setattr(installer.sys, "stdin", type("Stdin", (), {"isatty": lambda self: is_tty})())


def answer(monkeypatch, *answers):
    queue, asked = list(answers), []

    def fake(prompt=""):
        asked.append(prompt)
        return queue.pop(0)
    monkeypatch.setattr("builtins.input", fake)
    return asked


def install(monkeypatch, *options, answers=("laptop", "100.64.0.1", TOKEN), tty=False):
    terminal(monkeypatch, tty)
    answer(monkeypatch, *answers)
    installer.main(["config", "--client", *options])


def client_of(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["client"]


def write_client(path, url, fingerprint=None, token=TOKEN):
    config = installer._example()  # pylint: disable=protected-access
    config["client"].update(name="laptop", token=token, bridge_url=url)
    if fingerprint:
        config["client"]["bridge_fingerprint"] = fingerprint
    path.parent.mkdir(exist_ok=True)
    jc.write_config(path, config)
    return path.read_bytes()


def stopped(call) -> str:
    with pytest.raises(SystemExit) as end:
        call()
    assert end.value.code not in (0, None)
    return str(end.value.code)


# ---------------------------------------------------------------- the example


def test_the_example_names_no_endpoint_and_no_pin():
    """Either one uncommented would break existing configs (check_config wants every key) or make a copy of the
    example look pinned."""
    client = installer._example()["client"]  # pylint: disable=protected-access
    assert client["bridge_url"] == "" and "bridge_fingerprint" not in client
    text = (PLUGIN / "config.yaml.example").read_text(encoding="utf-8")
    assert '# bridge_url: "wss://' in text and "# bridge_fingerprint:" in text


def test_an_existing_ws_config_without_a_pin_is_still_accepted(path):
    write_client(path, "ws://100.64.0.1:9999")
    installer.check_config(path, server=False)


@pytest.mark.parametrize(("config", "new"), [
    ({}, True),
    ({"client": {"token": TOKEN}}, True),
    ({"client": {"token": TOKEN, "bridge_url": ""}}, True),
    ({"client": {"token": "replace-with-a-long-random-string", "bridge_url": OLD_EXAMPLE_URL}}, True),
    ({"client": {"token": TOKEN, "bridge_url": OLD_EXAMPLE_URL}}, False),
    ({"client": {"token": "replace-with-a-long-random-string", "bridge_url": "ws://100.64.0.1:9999"}}, False),
    ({"client": {"bridge_fingerprint": PIN}}, False),
    ({"client": {"bridge_url": "wss://100.64.0.1:10000"}}, False),
    ({"bridge": {"host": "100.64.0.1", "port": 9999}}, False),
    ({"bridge": {}}, True),
])
def test_which_client_configs_are_new(config, new):
    assert installer.client_is_new(config) is new


# ---------------------------------------------------------------- installer.py config --client


@pytest.mark.parametrize(("options", "url"), [
    (["--fingerprint", PIN], "wss://100.64.0.1:10000"),
    (["--fingerprint", ":".join(["AB"] * 32)], "wss://100.64.0.1:10000"),
    (["--fingerprint", PIN, "--port", "8001"], "wss://100.64.0.1:8001"),
])
def test_install_with_a_fingerprint_writes_a_pinned_config(monkeypatch, path, no_sockets, capsys, options, url):
    install(monkeypatch, *options)
    client = client_of(path)
    assert (client["bridge_url"], client["bridge_fingerprint"], client["token"]) == (url, PIN, TOKEN)
    assert "ai-connect status" in capsys.readouterr().out
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(("options", "url"), [
    (["--plain"], "ws://100.64.0.1:9999"),
    (["--plain", "--port", "8000"], "ws://100.64.0.1:8000"),
])
def test_install_plain_writes_ws_and_warns(monkeypatch, path, capsys, options, url):
    install(monkeypatch, *options)
    assert client_of(path)["bridge_url"] == url and "bridge_fingerprint" not in client_of(path)
    out = capsys.readouterr().out
    assert "plain ws://" in out and "ai-connect pin" in out


def test_install_on_a_terminal_asks_for_the_fingerprint(monkeypatch, path):
    install(monkeypatch, answers=(PIN, "laptop", "100.64.0.1", TOKEN), tty=True)
    assert client_of(path)["bridge_url"] == "wss://100.64.0.1:10000"
    assert client_of(path)["bridge_fingerprint"] == PIN


@pytest.mark.parametrize("tty", [False, True], ids=["non-interactive", "empty-answer"])
def test_install_without_a_transport_is_refused(monkeypatch, path, no_sockets, tty):
    why = stopped(lambda: install(monkeypatch, answers=("",) if tty else (), tty=tty))
    assert "--fingerprint" in why and "--plain" in why
    assert not path.parent.exists()


def test_install_on_a_closed_terminal_is_refused(monkeypatch, path):
    """Windows calls NUL a terminal: input() then ends in EOFError."""
    terminal(monkeypatch, True)

    def closed(_prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", closed)
    assert "--plain" in stopped(lambda: installer.main(["config", "--client"]))
    assert not path.exists()


@pytest.mark.parametrize("options", [
    ["--fingerprint", "abcd"], ["--fingerprint", ""], ["--fingerprint=" + PIN, "--port", "0"],
    ["--plain", "--port", "65536"], ["--plain", "--port", ""], ["--plain", "--fingerprint", PIN],
])
def test_install_refuses_a_bad_option(monkeypatch, path, no_sockets, options):
    stopped(lambda: install(monkeypatch, *options, answers=()))
    assert not path.exists()


@pytest.mark.parametrize("options", [["--plain"], ["--fingerprint", PIN], ["--port", "10000"]])
def test_server_mode_refuses_the_client_options(monkeypatch, path, options):
    terminal(monkeypatch, False)
    answer(monkeypatch)
    assert "--client" in stopped(lambda: installer.main(["config", "--server", *options]))
    assert not path.exists()


@pytest.mark.parametrize(("url", "pin", "options"), [
    ("ws://100.64.0.1:9999", None, []),
    ("ws://100.64.0.1:9999", None, ["--plain"]),
    ("ws://100.64.0.1:9999", None, ["--plain", "--port", "9999"]),
    ("wss://100.64.0.1:10000", PIN, []),
    ("wss://100.64.0.1:10000", PIN, ["--fingerprint", ":".join(["AB"] * 32)]),
    ("wss://100.64.0.1:10000", PIN, ["--fingerprint", PIN, "--port", "10000"]),
])
def test_an_install_rerun_keeps_an_existing_config(monkeypatch, path, no_sockets, capsys, url, pin, options):
    before = write_client(path, url, pin)
    install(monkeypatch, *options, answers=())
    assert path.read_bytes() == before
    assert ("ai-connect pin" in capsys.readouterr().out) is (pin is None)


@pytest.mark.parametrize(("url", "pin", "options", "says"), [
    ("wss://100.64.0.1:10000", PIN, ["--plain"], "pinned"),
    ("wss://100.64.0.1:10000", PIN, ["--fingerprint", OTHER_PIN], "ai-connect pin"),
    ("wss://100.64.0.1:10000", PIN, ["--fingerprint", PIN, "--port", "8001"], "--port"),
    ("wss://100.64.0.1:10000", None, ["--plain"], "pinned"),  # half a pin
    ("ws://100.64.0.1:9999", None, ["--fingerprint", PIN], "ai-connect pin"),
    ("ws://100.64.0.1:9999", None, ["--plain", "--port", "8000"], "--port"),
])
def test_an_install_rerun_refuses_to_look_like_it_changed_the_transport(monkeypatch, path, no_sockets, url, pin,
                                                                       options, says):
    before = write_client(path, url, pin)
    assert says in stopped(lambda: install(monkeypatch, *options, answers=()))
    assert path.read_bytes() == before


@pytest.mark.parametrize(("url", "token"), [("", TOKEN), (OLD_EXAMPLE_URL, "replace-with-a-long-random-string")],
                         ids=["no-url", "old-example"])
@pytest.mark.parametrize("options", [["--plain"], ["--fingerprint", PIN], ["--port", "10000"]],
                         ids=["plain", "fingerprint", "port"])
def test_a_rerun_over_a_config_that_names_no_bridge_gives_a_step_that_works(monkeypatch, path, no_sockets, url, token,
                                                                           options):
    """`ai-connect pin` refuses such a config ("join a Bridge first"), and "Config kept" would read as done."""
    before = write_client(path, url, token=token)
    why = stopped(lambda: install(monkeypatch, *options, answers=()))
    assert "names no Bridge" in why and "ai-connect join" in why and "move" in why and "ai-connect pin" not in why
    assert path.read_bytes() == before


def test_a_rerun_without_options_over_such_a_config_says_to_join(monkeypatch, path, tmp_path, capsys, no_sockets):
    before = write_client(path, "")
    install(monkeypatch, answers=())
    out = capsys.readouterr().out
    assert "ai-connect join" in out and "ai-connect pin" not in out and path.read_bytes() == before
    # The step it names does work on this file
    token_file = tmp_path / "t.token"
    token_file.write_text("a" * 64, encoding="utf-8")
    code, _out, err = token_join(capsys, path, token_file, "--fingerprint", PIN, "--offline", "--force")
    assert code == 0, err
    assert client_of(path)["bridge_fingerprint"] == PIN


def test_deploys_finish_needs_no_transport(monkeypatch, path):
    terminal(monkeypatch, False)
    monkeypatch.setattr(installer, "_ask", lambda question, default=None: {"Peer name of this machine": "desk"}.get(
        question, TOKEN if "token" in question else "100.64.0.1"))
    installer.write_config(server=False, config_path=path,
                           finish=lambda config: config["client"].update(bridge_url="wss://100.64.0.1:10000",
                                                                        bridge_fingerprint=PIN))
    assert client_of(path)["bridge_fingerprint"] == PIN


# ---------------------------------------------------------------- ai-connect join <code>


def plain_code(bridge_config, bridge, capsys):
    code, out, err = ai(capsys, bridge_config, "bridge", "invite", "--name", "laptop", "--plain", "--host",
                        "127.0.0.1", "--port", str(bridge.port))
    assert code == 0, err
    return code_in(out)


def tls_code(bridge_config, bridge, capsys):
    code, out, err = ai(capsys, bridge_config, "bridge", "invite", "--name", "laptop", "--host", "127.0.0.1",
                        "--port", str(bridge.tls_port))
    assert code == 0, err
    return code_in(out)


def unpinned(path):
    return write_client(path, OLD_EXAMPLE_URL, token="e" * 64)


def copy_of(path, url):
    return write_client(path, url, token=installer._placeholder_token())  # pylint: disable=protected-access


@pytest.mark.parametrize("existing", ["none", "old-example", "new-example"])
@pytest.mark.parametrize(("flags", "says"), [([], "--plain"), (["--unpin"], "--plain")])
def test_a_plain_code_on_a_new_machine_is_refused_and_not_spent(bridge_config, path, capsys, tmp_path, existing,
                                                               flags, says):
    before = None
    if existing != "none":
        before = copy_of(path, OLD_EXAMPLE_URL if existing == "old-example" else "")
    with LiveBridge(bridge_config, tmp_path) as bridge:
        text = plain_code(bridge_config, bridge, capsys)
        for more in ([], ["--dry-run"]):
            code, out, err = ai(capsys, path, "join", text, *flags, *more)
            assert code == 2 and says in err, out + err
        assert [e["state"] for e in jc.pending_names(bridge_config)] == ["pending"]
    assert path.read_bytes() == before if before else not path.exists()


def test_a_tls_code_joins_a_new_machine_over_wss(bridge_config, path, capsys, tmp_path):
    with LiveBridge(bridge_config, tmp_path) as bridge:
        text = tls_code(bridge_config, bridge, capsys)
        code, out, err = ai(capsys, path, "join", text, "--dry-run")
        assert code == 0 and "wss://" in out and not path.exists(), err
        code, _out, err = ai(capsys, path, "join", text)
        assert code == 0, err
    assert client_of(path)["bridge_url"].startswith("wss://") and client_of(path)["bridge_fingerprint"]


def test_a_plain_code_with_plain_joins_a_new_machine_over_ws(bridge_config, path, capsys, tmp_path):
    with LiveBridge(bridge_config, tmp_path) as bridge:
        text = plain_code(bridge_config, bridge, capsys)
        code, out, err = ai(capsys, path, "join", text, "--plain", "--dry-run")
        assert code == 0 and "plain ws://" in out and not path.exists(), err
        code, out, err = ai(capsys, path, "join", text, "--plain")
        assert code == 0 and "WARNING" in out, err
    assert client_of(path)["bridge_url"] == f"ws://127.0.0.1:{bridge.port}"


@pytest.mark.parametrize("flags", [["--force"], ["--force", "--plain"]])
def test_a_plain_code_still_joins_an_unpinned_machine_again(bridge_config, path, capsys, tmp_path, flags):
    unpinned(path)
    with LiveBridge(bridge_config, tmp_path) as bridge:
        code, out, err = ai(capsys, path, "join", plain_code(bridge_config, bridge, capsys), *flags)
        assert code == 0 and "WARNING" in out, err
    assert client_of(path)["bridge_url"] == f"ws://127.0.0.1:{bridge.port}"


@pytest.mark.parametrize("flags", [["--plain"], ["--plain", "--force"]])
def test_a_tls_code_refuses_plain(bridge_config, path, capsys, tmp_path, flags):
    with LiveBridge(bridge_config, tmp_path) as bridge:
        code, _out, err = ai(capsys, path, "join", tls_code(bridge_config, bridge, capsys), *flags)
        assert code == 2 and "bridge invite --plain" in err
        assert [e["state"] for e in jc.pending_names(bridge_config)] == ["pending"]
    assert not path.exists()


def test_a_plain_code_refuses_plain_on_a_pinned_machine(bridge_config, path, capsys, tmp_path):
    before = write_client(path, "wss://127.0.0.1:10000", PIN)
    with LiveBridge(bridge_config, tmp_path) as bridge:
        code, _out, err = ai(capsys, path, "join", plain_code(bridge_config, bridge, capsys), "--force", "--plain")
        assert code == 2 and "pinned" in err
        assert [e["state"] for e in jc.pending_names(bridge_config)] == ["pending"]
    assert path.read_bytes() == before


def test_a_plain_code_with_a_fingerprint_names_the_invite_to_use(path, capsys, no_sockets):
    text = jc.encode(jc.JoinCode("127.0.0.1", 9999, jc.NO_FINGERPRINT, b"s" * 16, "laptop", 4_000_000_000))
    code, _out, err = ai(capsys, path, "join", text, "--fingerprint", PIN)
    assert code == 2 and "bridge invite" in err and not path.exists()


@pytest.mark.parametrize("other", [["--fingerprint", PIN], ["--unpin"]])
def test_plain_excludes_the_other_transport_options(path, capsys, other):
    with pytest.raises(SystemExit) as end:
        ai(capsys, path, "join", "--plain", *other)
    assert end.value.code == 2 and not path.exists()


# ---------------------------------------------------------------- ai-connect join --token-file


def token_join(capsys, path, token_file, *more):
    return ai(capsys, path, "join", "--token-file", str(token_file), "--bridge", "127.0.0.1:9999", "--name", "desk",
              *more)


@pytest.mark.parametrize("existing", [None, "", OLD_EXAMPLE_URL])
@pytest.mark.parametrize("flags", [[], ["--unpin"], ["--offline"], ["--dry-run"]])
def test_a_token_join_on_a_new_machine_reads_and_sends_nothing(path, tmp_path, capsys, no_sockets, existing, flags):
    before = None if existing is None else copy_of(path, existing)
    # Missing: reading it first would answer "cannot read the token file"
    code, out, err = token_join(capsys, path, tmp_path / "missing.token", *flags)
    assert code == 2 and "--fingerprint" in err and "--plain" in err and "token file" not in err, out + err
    assert path.read_bytes() == before if before else not path.exists()


def test_a_token_join_refuses_plain_on_a_pinned_machine(path, tmp_path, capsys, no_sockets):
    before = write_client(path, "wss://127.0.0.1:10000", PIN)
    code, _out, err = token_join(capsys, path, tmp_path / "missing.token", "--force", "--plain")
    assert code == 2 and "pinned" in err and path.read_bytes() == before


@pytest.mark.parametrize(("flags", "url", "pin"), [
    (["--plain"], "ws://127.0.0.1:9999", None),
    (["--plain", "--offline"], "ws://127.0.0.1:9999", None),
    (["--fingerprint", PIN, "--offline"], "wss://127.0.0.1:9999", PIN),
])
def test_a_token_join_on_a_new_machine_writes_the_asked_transport(path, tmp_path, capsys, no_sockets, flags, url, pin):
    token_file = tmp_path / "t.token"
    token_file.write_text("a" * 64, encoding="utf-8")
    code, _out, err = token_join(capsys, path, token_file, *flags)
    assert code == 0, err
    assert client_of(path)["bridge_url"] == url and client_of(path).get("bridge_fingerprint") == pin


@pytest.mark.parametrize("flags", [["--force"], ["--force", "--plain"]])
def test_a_token_join_still_rejoins_an_unpinned_machine(path, tmp_path, capsys, flags):
    unpinned(path)
    token_file = tmp_path / "t.token"
    token_file.write_text("a" * 64, encoding="utf-8")
    code, out, err = token_join(capsys, path, token_file, *flags)
    assert code == 0 and "WARNING" in out, err
    assert client_of(path)["bridge_url"] == "ws://127.0.0.1:9999"


# ---------------------------------------------------------------- install.sh and install.ps1


BASH = shutil.which("bash")


def stand_in(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.mark.skipif(BASH is None or os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="needs a non-root POSIX bash")
@pytest.mark.parametrize(("options", "passed"), [
    ([f"--fingerprint={PIN}", "--port=8001"], f"[--fingerprint={PIN}][--port=8001]"),
    (["--plain"], "[--plain]"),
    (["--fingerprint="], "[--fingerprint=]"),
    ([], ""),
])
def test_install_sh_passes_the_transport_to_installer(tmp_path, options, passed):
    plugin, home, log = tmp_path / "plugin", tmp_path / "home", tmp_path / "python.log"
    plugin.mkdir()
    shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
    (plugin / "requirements.txt").write_text("", encoding="utf-8")
    # The venv's Python: logs the config step and ends the script there, so nothing else runs
    stand_in(home / ".local" / "share" / "ai-connect" / "venv" / "bin" / "python",
             f'case "$1" in */installer.py) shift; printf "[%s]" "$@" > "{log}"; exit 7 ;; esac; exit 0')
    stand_in(tmp_path / "bin" / "uname", "echo Linux")
    result = subprocess.run([BASH, str(plugin / "install.sh"), "--client", *options], capture_output=True, text=True,
                            check=False, stdin=subprocess.DEVNULL, timeout=60,
                            env={"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(home), "USER": "t"})
    assert result.returncode == 7, result.stdout + result.stderr
    assert log.read_text(encoding="utf-8") == f"[config][--client]{passed}"


PWSH = shutil.which("pwsh") or shutil.which("powershell")

# The two functions of install.ps1 alone: nothing else of it runs
PS_RUN = """
$ErrorActionPreference = 'Stop'
$ast = [Management.Automation.Language.Parser]::ParseFile($env:T_INSTALL, [ref]$null, [ref]$null)
$names = 'Get-TransportArguments', 'Get-TransportSwitches'
$found = $ast.FindAll({ param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and
    $names -contains $n.Name }, $true)
if (@($found).Count -ne 2) { throw 'functions not found' }
$found | ForEach-Object { . ([scriptblock]::Create($_.Extent.Text)) }
$given = @{}
if ($env:T_FINGERPRINT) { $given['Fingerprint'] = $env:T_FINGERPRINT }
if ($env:T_PORT) { $given['Port'] = $env:T_PORT }
if ($env:T_PLAIN) { $given['Plain'] = [switch]$true }
'args ' + (@(Get-TransportArguments $given) -join ' ')
'switches ' + (@(Get-TransportSwitches $given) -join ' ')
"""


def run_ps(tmp_path, **given):
    script = tmp_path / "run.ps1"
    script.write_text(PS_RUN, encoding="utf-8")
    env = {**os.environ, "T_INSTALL": str(PLUGIN / "install.ps1"), "T_FINGERPRINT": "", "T_PORT": "", "T_PLAIN": "",
           **given}
    return subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", str(script)], capture_output=True,
                          text=True, check=False, stdin=subprocess.DEVNULL, env=env, timeout=120)


@pytest.mark.skipif(not PWSH, reason="needs PowerShell")
@pytest.mark.parametrize(("given", "args", "switches"), [
    ({"T_FINGERPRINT": PIN, "T_PORT": "8001"}, f"--fingerprint={PIN} --port=8001",
     f'-Fingerprint "{PIN}" -Port "8001"'),
    ({"T_PLAIN": "1"}, "--plain", "-Plain"),
    ({}, "", ""),
])
def test_install_ps1_passes_the_transport_on_and_keeps_it_across_elevation(tmp_path, given, args, switches):
    result = run_ps(tmp_path, **given)
    assert result.returncode == 0, result.stderr
    lines = [line.rstrip() for line in result.stdout.splitlines()]
    assert lines == [f"args {args}".rstrip(), f"switches {switches}".rstrip()]


@pytest.mark.skipif(not PWSH, reason="needs PowerShell")
def test_install_ps1_refuses_a_value_that_would_leave_its_quotes(tmp_path):
    result = run_ps(tmp_path, T_FINGERPRINT='ab" -Server "')
    assert result.returncode != 0 and "switches" not in result.stdout


def test_both_installers_use_the_transport_options():
    ps1 = (PLUGIN / "install.ps1").read_text(encoding="utf-8")
    assert "'config', \"--$Mode\") + @(Get-TransportArguments $PSBoundParameters)" in ps1
    assert "$Switches += @(Get-TransportSwitches $PSBoundParameters)" in ps1
    assert 'config --"$MODE" "${ALLOW_ROOT[@]}" "${TRANSPORT[@]}"' in (PLUGIN / "install.sh").read_text(
        encoding="utf-8")
