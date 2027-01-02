"""Which ports the Bridge's firewall rule opens (ADR 0012, CLDDEV-272): taken from config.yaml.

Only wss:// with server.tls.required, only ws:// with TLS off, both otherwise. Every firewall tool here is a
fake: tests/fake_deploy_bin.py for deploy, PowerShell functions for install.ps1's two functions.
"""
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import firewall_ports
import installer
from deploy_box import NATIVE, PLUGIN, PWSH, SUBNET, Box, OwnBridge, Phase, output

RULE = "AI-Connect Bridge"


# ---------------------------------------------------------------- the rule


@pytest.mark.parametrize("args, ports", [
    ((9999, 10000, False), [9999, 10000]),
    ((9999, 10000, True), [10000]),
    ((9999, 0, False), [9999]),
    ((8000, 8443, True), [8443]),
    ((9999, 9999, True), [9999]),
    ((9999, 0, True), []),
])
def test_listen_ports(args, ports):
    assert firewall_ports.listen_ports(*args) == ports


# ---------------------------------------------------------------- installer.py ports


def ports_step(tmp_path, monkeypatch, capsys, text: str | None) -> tuple[int, str, str]:
    path = tmp_path / "config.yaml"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(installer, "CONFIG_PATH", path)
    code = 0
    try:
        installer.main(["ports"])
    except SystemExit as err:
        code = 1 if isinstance(err.code, str) else err.code
        print(err.code, file=sys.stderr)
    got = capsys.readouterr()
    return code, got.out, got.err


@pytest.mark.parametrize("server, lines", [
    ({"port": 9999}, ["open 9999 10000"]),
    ({"port": 9999, "tls": {"required": True}}, ["open 10000", "closed 9999"]),
    ({"port": 9999, "tls": {"enabled": False}}, ["open 9999"]),
    ({"port": 8000, "tls": {"port": 8443, "required": True}}, ["open 8443", "closed 8000"]),
    ({"port": 8000}, ["open 8000 8001"]),
])
def test_installer_ports(tmp_path, monkeypatch, capsys, server, lines):
    code, out, _err = ports_step(tmp_path, monkeypatch, capsys, yaml.safe_dump({"server": server}))
    assert code == 0 and out.splitlines() == lines


@pytest.mark.parametrize("text", [
    None,
    "server: [",
    "- not a mapping\n",
    "server: {}\n",
    "server: {port: 0}\n",
    "server: {port: 70000}\n",
    "server: {port: 65535}\n",
    "server: {port: secret-looking-value}\n",
    "server: {port: 9999, tls: {required: 'yes'}}\n",
    "server: {port: 9999, tls: {required: true, enabled: false}}\n",
    "server: {port: 9999, tls: {port: 70000}}\n",
    "server: {port: 9999, tls: {required: true, port: 0}}\n",
])
def test_installer_ports_refuses_what_it_cannot_read(tmp_path, monkeypatch, capsys, text):
    code, out, err = ports_step(tmp_path, monkeypatch, capsys, text)
    assert code != 0 and "open" not in out and "secret-looking-value" not in out + err


# ---------------------------------------------------------------- deploy


def set_tls(box: Box, **tls) -> None:
    config = box.config()
    config["server"]["tls"] = tls
    box.config_file.write_text(yaml.safe_dump(config), encoding="utf-8")


def rich(port: int, subnet: str = SUBNET) -> str:
    return f'rule family="ipv4" source address="{subnet}" port port="{port}" protocol="tcp" accept'


def test_required_closes_the_ws_port_with_ufw(tmp_path, venv):
    box = Box(tmp_path, venv, "linux")
    with OwnBridge(box) as own:
        port = own.server.port
        assert box.deploy(*own.args).returncode == 0
        set_tls(box, required=True)
        dry = Phase(box, *own.args, "--dry-run")
        again = Phase(box, *own.args)
        status = box.deploy("status", extra_env={"AI_CONNECT_DEPLOY_ROOT": "1"})
    assert dry.res.returncode == 0 and dry.changed_nothing(), dry.text
    assert again.res.returncode == 0, again.text
    assert [line.split("/tcp")[0] for line in box.state()["ufw"]] == [str(port + 1)]
    assert f"rule present for {SUBNET} on port {port + 1}" in status.stdout


def test_required_closes_the_ws_port_with_netsh(tmp_path, venv):
    box = Box(tmp_path, venv, "windows")
    with OwnBridge(box) as own:
        port = own.server.port
        assert box.deploy(*own.args).returncode == 0
        set_tls(box, required=False)  # a Bridge that serves ws:// too: a new one does not
        assert box.deploy(*own.args).returncode == 0
        assert box.state()["rule_ports"][RULE] == f"{port},{port + 1}"
        set_tls(box, required=True)
        again = Phase(box, *own.args)
        same = Phase(box, *own.args)
    assert again.res.returncode == 0, again.text
    assert box.state()["rule_ports"] == {RULE: str(port + 1)} and box.state()["rules"] == {RULE: SUBNET}
    assert same.mutations == [] and "already done: netsh rule" in same.out


def test_required_removes_the_ws_rule_with_firewalld_and_nothing_else(tmp_path, venv):
    box = Box(tmp_path, venv, "linux")
    box.remove_tool("ufw")
    with OwnBridge(box) as own:
        port = own.server.port
        assert box.deploy(*own.args).returncode == 0
        theirs = [rich(port, "10.0.0.0/8"), rich(22)]
        box.set(fw_permanent=box.state()["fw_permanent"] + theirs, fw_runtime=box.state()["fw_runtime"] + theirs)
        set_tls(box, required=True)
        dry = Phase(box, *own.args, "--dry-run")
        again = Phase(box, *own.args)
        same = Phase(box, *own.args)
    assert dry.res.returncode == 0 and dry.changed_nothing(), dry.text
    assert again.res.returncode == 0, again.text
    for key in ("fw_permanent", "fw_runtime"):
        assert box.state()[key] == [rich(port + 1), *theirs]
    assert same.mutations == [], same.text


@pytest.mark.parametrize("target", ["linux", "windows"])
def test_an_unreadable_tls_section_changes_no_firewall_rule(tmp_path, venv, target):
    box = Box(tmp_path, venv, target)
    with OwnBridge(box) as own:
        assert box.deploy(*own.args).returncode == 0
        before = {key: box.state().get(key) for key in ("ufw", "rules", "rule_ports")}
        set_tls(box, required="yes")
        again = Phase(box, *own.args)
    assert {key: box.state().get(key) for key in before} == before, again.text
    assert not [c for c in again.mutations if c[0] in ("ufw", "netsh", "firewall-cmd")]


@pytest.mark.parametrize("tool", ["ufw", "firewalld", "netsh"])
def test_uninstall_removes_a_leftover_ws_rule_of_a_required_bridge(tmp_path, venv, tool):
    box = Box(tmp_path, venv, "windows" if tool == "netsh" else "linux")
    if tool == "firewalld":
        box.remove_tool("ufw")
    with OwnBridge(box) as own:
        assert box.deploy(*own.args).returncode == 0  # opens both, as before required was set
        set_tls(box, required=True)
        res = box.deploy("uninstall", "--yes", "--port", str(own.server.port))
    assert res.returncode == 0, output(res)
    assert not any(box.state().get(key) for key in ("ufw", "rules", "fw_permanent", "fw_runtime"))


# ---------------------------------------------------------------- install.ps1


PS_FAKES = r"""
$ErrorActionPreference = 'Stop'
$ast = [Management.Automation.Language.Parser]::ParseFile($env:T_INSTALL, [ref]$null, [ref]$null)
foreach ($name in 'Get-BridgePorts', 'Set-BridgeFirewall') {
    $found = $ast.Find({ param($n)
        $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name }, $true)
    . ([scriptblock]::Create($found.Extent.Text))
}
$FirewallRule = 'AI-Connect Bridge'
function Get-NetFirewallRule { param($DisplayName, $ErrorAction) if ($env:T_OPEN) { 'rule' } }
function Get-NetFirewallPortFilter { param($AssociatedNetFirewallRule)
    [pscustomobject]@{ LocalPort = [string[]]($env:T_OPEN -split ',') } }
function New-NetFirewallRule { param($DisplayName, $Direction, $Protocol, $LocalPort, $RemoteAddress, $Action, $Profile)
    Add-Content $env:T_LOG "new $($LocalPort -join ',') $RemoteAddress" }
function Set-NetFirewallRule { param($DisplayName, $LocalPort) Add-Content $env:T_LOG "set $($LocalPort -join ',')" }
foreach ($cmd in 'Get-NetFirewallRule', 'Get-NetFirewallPortFilter', 'New-NetFirewallRule', 'Set-NetFirewallRule') {
    if ((Get-Command $cmd).CommandType -ne 'Function') { throw "$cmd is not the fake" }
}
$ports = @(Get-BridgePorts $env:T_PYTHON $env:T_INSTALLER)
Set-BridgeFirewall $ports '100.64.0.0/10'
"""


def run_ps(tmp_path: Path, answer: str, code: int, existing: str) -> list[str]:
    log = tmp_path / "calls.txt"
    log.write_text("", encoding="utf-8")
    stub = tmp_path / "stub_installer.py"
    stub.write_text(f"import sys\nprint({answer!r}, end='')\nsys.exit({code})\n", encoding="utf-8")
    script = tmp_path / "run.ps1"
    script.write_text(PS_FAKES, encoding="utf-8")
    env = dict(os.environ, T_INSTALL=str(PLUGIN / "install.ps1"), T_PYTHON=sys.executable,
               T_INSTALLER=str(stub), T_OPEN=existing, T_LOG=str(log))
    res = subprocess.run([PWSH, "-NoProfile", "-NonInteractive", "-File", str(script)], capture_output=True,
                         text=True, check=False, stdin=subprocess.DEVNULL, env=env, timeout=120)
    assert res.returncode == 0, output(res)
    return log.read_text(encoding="utf-8").splitlines()


@pytest.mark.skipif(NATIVE != "windows" or not PWSH, reason="install.ps1 is Windows'")
@pytest.mark.parametrize("answer, code, existing, calls", [
    ("open 10000\nclosed 9999\n", 0, "9999,10000", ["set 10000"]),
    ("open 10000\nclosed 9999\n", 0, "", ["new 10000 100.64.0.0/10"]),
    ("open 9999\n", 0, "9999,10000", ["set 9999"]),
    ("open 9999 10000\n", 0, "9999", ["set 9999,10000"]),
    ("open 9999 10000\n", 0, "10000,9999", []),
    ("", 1, "9999,10000", []),
    ("", 1, "", []),
    ("open 10000\n", 1, "9999,10000", []),
])
def test_install_ps1_firewall(tmp_path, answer, code, existing, calls):
    assert run_ps(tmp_path, answer, code, existing) == calls
