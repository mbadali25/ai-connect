"""install.sh on macOS: what it refuses, what it allows, and no sudo on a client's uninstall.

Runs a copy of install.sh under bash with stand-ins for uname, python3, sudo and systemctl. No
stand-in python can make a venv, so an allowed install stops before anything is installed.
"""
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

INSTALL_SH = Path(__file__).resolve().parent.parent / "install.sh"
BASH = shutil.which("bash")
UNITS = ("/etc/systemd/system/ai-connect.service", "/etc/systemd/system/ai-connect-mcp.service",
         "/etc/polkit-1/rules.d/50-ai-connect.rules")

pytestmark = pytest.mark.skipif(
    BASH is None or os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs a non-root POSIX bash",
)


def stand_in(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def run(tmp_path: Path, system: str, *args: str, answers: str = "",
        python3: str = "exit 1") -> subprocess.CompletedProcess:
    fakes, plugin, home = tmp_path / "bin", tmp_path / "plugin", tmp_path / "home"
    for folder in (plugin, home):
        folder.mkdir(exist_ok=True)
    log = f'echo "$*" >> "{tmp_path}/sudo.log"'
    for name, body in (("uname", f"echo {system}"), ("python3", python3), ("sudo", log), ("systemctl", log)):
        stand_in(fakes / name, body)
    shutil.copy(INSTALL_SH, plugin / "install.sh")
    (plugin / "state_hooks.py").write_text("", encoding="utf-8")
    return subprocess.run([BASH, str(plugin / "install.sh"), *args], capture_output=True, text=True, check=False,
                          input=answers, env={"PATH": f"{fakes}:/usr/bin:/bin", "HOME": str(home)}, timeout=60)


@pytest.mark.parametrize("args", [("--server",), ("--client", "--http"), ("--http",)])
def test_macos_refuses_services(tmp_path, args):
    result = run(tmp_path, "Darwin", *args)
    assert result.returncode == 1 and "macOS is a client only" in result.stderr
    assert not (tmp_path / "plugin" / "venv").exists()


@pytest.mark.parametrize("system,args", [("Darwin", ("--client",)), ("Darwin", ()), ("Linux", ("--server",))])
def test_allowed_modes_reach_the_python_check_which_refuses_an_old_python(tmp_path, system, args):
    result = run(tmp_path, system, *args)
    assert result.returncode == 1 and "Python 3.11 or newer is needed" in result.stderr
    assert "macOS is a client only" not in result.stderr
    assert "Which installation?" not in result.stdout
    assert not (tmp_path / "plugin" / "venv").exists()


def test_a_current_python_passes_the_check(tmp_path):
    # Passes the version check, then fails to make the venv
    result = run(tmp_path, "Darwin", "--client", python3='[ "$1" = -c ] && exit 0; echo "made: $*"; exit 7')
    assert result.returncode == 7, result.stderr
    assert "made: -m venv" in result.stdout and "Python 3.11 or newer" not in result.stderr


def test_an_old_venv_is_refused_although_python3_is_current(tmp_path):
    # It runs ("import sys") but fails the version check; one that does not run at all is remade
    venv = tmp_path / "home" / ".local" / "share" / "ai-connect" / "venv"
    stand_in(venv / "bin" / "python", '[ "$2" = "import sys" ] && exit 0\nexit 1')
    result = run(tmp_path, "Darwin", "--client", python3="exit 0")
    assert result.returncode == 1 and "Python 3.11 or newer is needed" in result.stderr
    assert "venv/bin/python is missing or older" in result.stderr


# os.path.exists, not Path.exists: polkit's rules folder is unreadable without root, and before
# Python 3.14 Path.exists raises there. install.sh's own -f test reads that as "not there" too
@pytest.mark.skipif(any(os.path.exists(path) for path in UNITS), reason="this machine has a Bridge installed")
def test_uninstalling_a_client_never_calls_sudo(tmp_path):
    result = run(tmp_path, "Darwin", "--uninstall", answers="y\nn\n")
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "sudo.log").exists()
