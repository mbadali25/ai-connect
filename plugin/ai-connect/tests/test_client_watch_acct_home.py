"""watch.sh finds the account's home without getent (macOS).

Each test runs a copy of watch.sh with a failing getent first on its fixed PATH. The venv "python"
is a stub that prints HOME. The account's home is only named (as HOME or the working directory):
nothing in it is read or written.
"""

import os
import subprocess
from pathlib import Path

import pytest

pwd = pytest.importorskip("pwd", reason="watch.sh hands over to watch.ps1 on Windows")

ROOT = Path(__file__).resolve().parents[1]
FIXED_PATH = 'PATH="/usr/bin:/bin:/usr/sbin:/sbin"'
ACCOUNT = pwd.getpwuid(os.getuid())


def _executable(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body, encoding="utf-8", newline="\n")
    path.chmod(0o755)


def _run(tmp_path: Path, home: str, cwd: Path, user: str = ACCOUNT.pw_name) -> str:
    """The HOME the watcher is started with, on a machine whose getent fails and whose id -un says user."""
    stubs, plugin, name = tmp_path / "stubs", tmp_path / "plugin", tmp_path / "username"
    name.write_text(user + "\n", encoding="utf-8")
    _executable(stubs / "getent", "exit 2\n")
    _executable(stubs / "id", f'[ "$1" = -un ] && exec cat "{name}"\nexec /usr/bin/id "$@"\n')
    _executable(plugin / "venv" / "bin" / "python", 'printf "HOME=%s" "$HOME"\n')
    source = (ROOT / "hooks" / "watch.sh").read_text(encoding="utf-8")
    assert source.count(FIXED_PATH) == 1
    script = plugin / "hooks" / "watch.sh"
    script.parent.mkdir(parents=True)
    script.write_text(source.replace(FIXED_PATH, f'PATH="{stubs}:/usr/bin:/bin"'), encoding="utf-8", newline="\n")
    env = {k: v for k, v in os.environ.items()
           if k not in ("OS", "CLAUDE_PROJECT_DIR", "AI_CONNECT_HOME", "AI_CONNECT_VENV")}
    env["HOME"] = home
    result = subprocess.run(["sh", str(script)], capture_output=True, text=True, check=False, env=env,
                            stdin=subprocess.DEVNULL, timeout=60, cwd=cwd)
    assert (result.returncode, result.stderr) == (0, "")
    return result.stdout


@pytest.mark.parametrize("where", ["in-the-home", "above-the-home"])
def test_a_session_in_or_above_the_home_keeps_home(tmp_path, where):
    home = Path(ACCOUNT.pw_dir)
    cwd = home if where == "in-the-home" else home.parent
    if not home.is_dir():
        pytest.skip("this account has no home directory")
    assert _run(tmp_path, str(home), cwd) == f"HOME={home}"


def test_a_fake_home_inside_the_project_is_replaced_by_the_accounts(tmp_path):
    fake = tmp_path / "project" / "fakehome"
    fake.mkdir(parents=True)
    assert _run(tmp_path, str(fake), tmp_path / "project") == f"HOME={ACCOUNT.pw_dir}"


@pytest.mark.parametrize("user", [
    "", "-", "+", "-x", "+1", "0", "1000", "a b", "a/b", "a:b", "x;touch PWNED", "$(touch PWNED)",
    "`touch PWNED`", "x\ntouch PWNED", "no-such-user.zz@example",
])
def test_a_hostile_or_unknown_name_gives_no_account_home_and_runs_nothing(tmp_path, user):
    project = tmp_path / "project"
    fake = project / "fakehome"
    fake.mkdir(parents=True)
    assert _run(tmp_path, str(fake), project, user=user) == "HOME="
    assert not list(tmp_path.rglob("PWNED"))
