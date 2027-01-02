"""install.sh and install.ps1 make their venv in the per-user place, outside the plugin directory, a rerun
keeps it, and each records in it that the installer made it and from which requirements.txt.

The installer runs from a throwaway plugin directory. install.sh gets a throwaway HOME and a stand-in python3
that only records what it was asked. install.ps1 makes a real venv in a temp folder, with pip kept offline
and empty requirements. Nothing is installed, registered or started (a client install needs no sudo or admin),
and AI_CONNECT_HOME / AI_CONNECT_VENV never leave the temp folders.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parents[1]
MARKER, DIGEST = ".ai-connect-installer", ".ai-connect-requirements.sha256"
SHARED = ".ai-connect-shared"

# "-m venv DIR" makes DIR/bin/python, a copy of this stub; every call is logged with the stub's own path
STUB = """#!/bin/sh
echo "$0 $*" >> "$CALLS"
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
    mkdir -p "$3/bin" && cp "$STUB" "$3/bin/python"
fi
exit 0
"""


def install_ps1(plugin: Path) -> None:
    """install.ps1 and the helper it checks folders outside the profile with."""
    (plugin / "deploy").mkdir(exist_ok=True)
    for name in ("install.ps1", "deploy/win_acl.ps1"):
        shutil.copy(PLUGIN / name, plugin / name)


def assert_recorded(venv: Path, requirements: Path) -> None:
    assert (venv / MARKER).is_file()
    lf = requirements.read_bytes().replace(b"\r", b"")
    assert (venv / DIGEST).read_text(encoding="utf-8").strip() == hashlib.sha256(lf).hexdigest()


@pytest.mark.skipif(os.name == "nt", reason="install.sh is Linux's; Windows has install.ps1")
@pytest.mark.parametrize("moved", [None, "AI_CONNECT_HOME", "AI_CONNECT_VENV"])
def test_the_venv_is_per_user_and_made_once(tmp_path, moved):
    plugin, home, bin_dir = tmp_path / "plugin", tmp_path / "home", tmp_path / "bin"
    for path in (plugin / "venv" / "bin", home, bin_dir):
        path.mkdir(parents=True)
    shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
    # CRLF, so the recorded digest is shown not to depend on the checkout's line endings
    (plugin / "requirements.txt").write_bytes(b"example==1.0\r\n")
    old = plugin / "venv" / "bin" / "python"
    old.write_text("older install\n", encoding="utf-8")
    stub = bin_dir / "python3"
    stub.write_text(STUB, encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV")}
    env.update(HOME=str(home), PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", STUB=str(stub),
               CALLS=str(tmp_path / "calls"), AI_CONNECT_ALLOW_ROOT="1")
    venv = home / ".local" / "share" / "ai-connect" / "venv"
    if moved:
        env[moved] = str(home / "moved")
        venv = home / "moved" / ("venv" if moved == "AI_CONNECT_HOME" else "")
    for _ in range(2):
        result = subprocess.run(["bash", str(plugin / "install.sh"), "--client"], capture_output=True, text=True,
                                check=False, env=env, stdin=subprocess.DEVNULL, timeout=60)
        assert result.returncode == 0, result.stderr
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert [c for c in calls if " -m venv " in c] == [f"{stub} -m venv {venv}"]
    assert [c for c in calls if c.endswith("installer.py claude")] == [
        f"{venv}/bin/python {plugin}/installer.py claude"] * 2
    assert old.read_text(encoding="utf-8") == "older install\n"
    assert_recorded(venv, plugin / "requirements.txt")


@pytest.mark.skipif(os.name == "nt", reason="install.sh is Linux's; Windows has install.ps1")
def test_the_digest_is_recorded_with_shasum_where_there_is_no_sha256sum(tmp_path):
    """macOS before 13 has only shasum. Here a sha256sum that fails like a missing one stands in."""
    plugin, home, bin_dir = tmp_path / "plugin", tmp_path / "home", tmp_path / "bin"
    for path in (plugin, home, bin_dir):
        path.mkdir()
    shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
    (plugin / "requirements.txt").write_bytes(b"example==1.0\r\n")
    hasher = "import hashlib,sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()+'  -')"
    for name, body in (("python3", STUB), ("sha256sum", "#!/bin/sh\nexit 127\n"),
                       ("shasum", f'#!/bin/sh\nexec "{sys.executable}" -c "{hasher}"\n')):
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV")}
    env.update(HOME=str(home), PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", STUB=str(bin_dir / "python3"),
               CALLS=str(tmp_path / "calls"), AI_CONNECT_ALLOW_ROOT="1")
    result = subprocess.run(["bash", str(plugin / "install.sh"), "--client"], capture_output=True, text=True,
                            check=False, env=env, stdin=subprocess.DEVNULL, timeout=60)
    assert result.returncode == 0, result.stderr
    assert_recorded(home / ".local" / "share" / "ai-connect" / "venv", plugin / "requirements.txt")


@pytest.mark.skipif(os.name == "nt", reason="install.sh is Linux's; Windows has install.ps1")
@pytest.mark.parametrize(("is_venv", "mark"), [(True, MARKER), (True, DIGEST), (True, SHARED), (True, None),
                                              (False, MARKER)],
                         ids=["installers-venv", "deploys-venv", "shared-venv", "someone-elses-venv",
                              "other-folder"])
def test_install_sh_clears_its_own_broken_venv_only(tmp_path, is_venv, mark):
    """A real python3: its venv module exits 0 over a dead interpreter link and leaves the link dead."""
    plugin, home, venv = tmp_path / "plugin", tmp_path / "home", tmp_path / "venv"
    for path in (plugin, home, venv / "bin"):
        path.mkdir(parents=True)
    shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
    (plugin / "requirements.txt").write_bytes(b"# nothing to install\n")
    # A test run as root has a HOME that root_policy.py refuses: pass that one check, the rest is real
    wrapper = tmp_path / "bin" / "python3"
    wrapper.parent.mkdir()
    wrapper.write_text(f'#!/bin/sh\ncase "$1" in *root_policy.py) exit 0 ;; esac\nexec "{shutil.which("python3")}" "$@"\n',
                       encoding="utf-8", newline="\n")
    wrapper.chmod(0o755)
    (plugin / "installer.py").write_text("", encoding="utf-8")
    (venv / "bin" / "python3").symlink_to(tmp_path / "removed" / "python3")
    (venv / "bin" / "python").symlink_to("python3")
    kept = venv / "kept.txt"
    kept.write_text("mine\n", encoding="utf-8")
    if is_venv:
        (venv / "pyvenv.cfg").write_text("home = /removed\n", encoding="utf-8")
    if mark:
        (venv / mark).touch()
    env = {k: v for k, v in os.environ.items() if k != "AI_CONNECT_HOME"}
    env.update(HOME=str(home), AI_CONNECT_VENV=str(venv), AI_CONNECT_ALLOW_ROOT="1", PIP_NO_INDEX="1",
               PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1",
               PATH=f"{wrapper.parent}{os.pathsep}{os.environ['PATH']}")
    result = subprocess.run(["bash", str(plugin / "install.sh"), "--client"], capture_output=True, text=True,
                            check=False, env=env, stdin=subprocess.DEVNULL, timeout=300)
    if is_venv and mark:
        assert result.returncode == 0, result.stdout + result.stderr
        assert not kept.exists()
        assert_recorded(venv, plugin / "requirements.txt")
    else:
        assert result.returncode != 0, result.stdout + result.stderr
        assert kept.read_text(encoding="utf-8") == "mine\n"
        assert not (venv / DIGEST).is_file() or mark == DIGEST


@pytest.mark.skipif(os.name != "nt", reason="install.ps1 is Windows'")
@pytest.mark.parametrize(("is_venv", "mark"), [(True, MARKER), (True, DIGEST), (True, None), (False, MARKER)],
                         ids=["installers-venv", "deploys-venv", "someone-elses-venv", "other-folder"])
def test_install_ps1_clears_its_own_broken_venv_only(tmp_path, is_venv, mark):
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell found")
    plugin, profile, venv = tmp_path / "plugin", tmp_path / "profile", tmp_path / "venv"
    for path in (plugin, profile):
        path.mkdir()
    install_ps1(plugin)
    (plugin / "requirements.txt").write_bytes(b"# nothing to install\r\n")
    (plugin / "installer.py").write_text("", encoding="utf-8")
    if is_venv:
        # A real venv whose base Python is gone
        subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, capture_output=True)
        (venv / "pyvenv.cfg").write_text(f"home = {tmp_path / 'removed'}\n", encoding="utf-8")
    old_package = venv / "Lib" / "site-packages" / "old.txt"
    old_package.parent.mkdir(parents=True, exist_ok=True)
    old_package.write_text("old\n", encoding="utf-8")
    if mark:
        (venv / mark).write_text("", encoding="utf-8")
    env ={k: v for k, v in os.environ.items()
           if k.upper() not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV", "PSMODULEPATH")}
    env.update(USERPROFILE=str(profile), AI_CONNECT_VENV=str(venv), PIP_NO_INDEX="1",
               PIP_CONFIG_FILE=os.devnull, PIP_DISABLE_PIP_VERSION_CHECK="1")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                             str(plugin / "install.ps1"), "-Client"], capture_output=True, text=True,
                            check=False, env=env, cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert old_package.exists() != bool(is_venv and mark)
    assert_recorded(venv, plugin / "requirements.txt")


@pytest.mark.skipif(os.name != "nt", reason="install.ps1 is Windows'")
@pytest.mark.parametrize("moved", ["AI_CONNECT_HOME", "AI_CONNECT_VENV"])
def test_install_ps1_venv_is_made_once_where_the_variables_say(tmp_path, moved):
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell found")
    plugin, profile = tmp_path / "plugin dir", tmp_path / "profile"
    # The directory the installer is started in: not one the venv is in, which would not be recorded
    project = tmp_path / "project"
    for path in (plugin, profile, project):
        path.mkdir()
    install_ps1(plugin)
    (plugin / "requirements.txt").write_bytes(b"# nothing to install\r\n")
    # Stands in for installer.py: notes which interpreter ran which step
    (plugin / "installer.py").write_text(
        "import pathlib, sys\nwith open(pathlib.Path(__file__).with_name('calls'), 'a', encoding='utf-8') as log:\n"
        "    log.write(sys.prefix + '|' + ' '.join(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'config':\n"
        "    config = pathlib.Path.home() / '.config' / 'ai-connect' / 'config.yaml'\n"
        "    config.parent.mkdir(parents=True, exist_ok=True)\n"
        "    config.touch()\n", encoding="utf-8")
    # PSModulePath from a PowerShell 7 parent breaks Windows PowerShell's own modules
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV", "PSMODULEPATH")}
    env.update(USERPROFILE=str(profile), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull,
               PIP_DISABLE_PIP_VERSION_CHECK="1")
    env[moved] = str(tmp_path / "moved")
    venv = tmp_path / "moved" / ("venv" if moved == "AI_CONNECT_HOME" else "")
    argv = [shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
            str(plugin / "install.ps1"), "-Client"]
    made = []
    for _ in range(2):
        result = subprocess.run(argv, capture_output=True, text=True, check=False, env=env, cwd=str(project),
                                stdin=subprocess.DEVNULL, timeout=300)
        assert result.returncode == 0, result.stdout + result.stderr
        made.append((venv / "pyvenv.cfg").stat().st_mtime_ns)
    assert made[0] == made[1]
    calls = [line.split("|") for line in (plugin / "calls").read_text(encoding="utf-8").splitlines()]
    assert [step for _, step in calls] == ["config --client", "stage", "claude"] * 2
    assert {Path(prefix).resolve() for prefix, _ in calls} == {venv.resolve()}
    assert not (plugin / "venv").exists()
    assert_recorded(venv, plugin / "requirements.txt")
    record = profile / ".config" / "ai-connect" / "venv-path"
    assert Path(record.read_text(encoding="utf-8-sig").strip()).resolve() == venv.resolve()
    # Started in a directory that holds the venv (and not the profile): the record goes
    result = subprocess.run(argv, capture_output=True, text=True, check=False, env=env, cwd=str(tmp_path / "moved"),
                            stdin=subprocess.DEVNULL, timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "not recorded" in result.stdout + result.stderr and not record.exists()
    # The venv and the runtime, outside the profile: what the installer made is restricted, nothing inherited
    made_folders = [venv] + ([tmp_path / "moved" / "runtime"] if moved == "AI_CONNECT_HOME" else [])
    for folder in made_folders:
        acl = subprocess.run(["icacls", str(folder)], check=True, capture_output=True, text=True).stdout
        assert "(I)" not in acl and "Authenticated Users" not in acl, acl


@pytest.mark.skipif(os.name != "nt", reason="install.ps1 is Windows'")
@pytest.mark.parametrize("mark", [None, "not-made-yet"])
def test_install_ps1_refuses_a_venv_others_can_change(tmp_path, mark):
    """An unmarked folder is not the installer's to restrict: it is refused and nothing in it runs. The same
    for an empty folder somebody else set up."""
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell found")
    plugin, profile, venv = tmp_path / "plugin", tmp_path / "profile", tmp_path / "shared"
    for path in (plugin, profile, venv):
        path.mkdir()
    install_ps1(plugin)
    (plugin / "requirements.txt").write_bytes(b"# nothing to install\r\n")
    if mark is None:
        (venv / "theirs.txt").write_text("theirs\n", encoding="utf-8")
    subprocess.run(["icacls", str(venv), "/grant", "*S-1-5-11:(OI)(CI)(M)"], check=True, capture_output=True)
    before = subprocess.run(["icacls", str(venv)], check=True, capture_output=True, text=True).stdout
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV", "PSMODULEPATH")}
    env.update(USERPROFILE=str(profile), AI_CONNECT_VENV=str(venv), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull)
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                             str(plugin / "install.ps1"), "-Client"], capture_output=True, text=True,
                            check=False, env=env, cwd=str(plugin), stdin=subprocess.DEVNULL, timeout=300)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "can be changed by another account" in result.stdout + result.stderr
    assert not (venv / "pyvenv.cfg").exists() and not (venv / MARKER).exists()
    assert subprocess.run(["icacls", str(venv)], check=True, capture_output=True, text=True).stdout == before


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
def test_secure_folder_restricts_only_what_is_marked(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN / "deploy"))
    import deploy_core  # pylint: disable=import-outside-toplevel,import-error
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))

    def acl(path: Path) -> str:
        return subprocess.run(["icacls", str(path)], check=True, capture_output=True, text=True).stdout

    def opened(path: Path) -> Path:
        path.mkdir(parents=True)
        subprocess.run(["icacls", str(path), "/grant", "*S-1-5-11:(OI)(CI)(M)"], check=True, capture_output=True)
        return path

    theirs = opened(tmp_path / "parent" / "shared")
    before = acl(theirs), acl(theirs.parent)
    with pytest.raises(deploy_core.Failure, match="changed by another account"):
        deploy_core.secure_folder(theirs, deploy_core.VENV_CHECK)
    assert (acl(theirs), acl(theirs.parent)) == before
    ours = opened(tmp_path / "parent" / "ours")
    (ours / MARKER).touch()
    with pytest.raises(deploy_core.Failure):  # a dry run or status: looked at, not changed
        deploy_core.secure_folder(ours, deploy_core.VENV_CHECK, restrict=False)
    deploy_core.secure_folder(ours, deploy_core.VENV_CHECK)
    assert "Authenticated Users" not in acl(ours) and "(I)" not in acl(ours)
    assert acl(theirs.parent) == before[1]
    deploy_core.secure_folder(tmp_path / "new", deploy_core.VENV_CHECK, create=True)
    assert "(I)" not in acl(tmp_path / "new")
    deploy_core.secure_folder(tmp_path / "absent", deploy_core.VENV_CHECK)
    assert not (tmp_path / "absent").exists()
    deploy_core.secure_folder(opened(tmp_path / "profile" / "v"), deploy_core.VENV_CHECK)  # in the profile: left


@pytest.mark.skipif(os.name == "nt", reason="POSIX ownership")
def test_stage_refuses_a_runtime_another_user_owns(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN))
    import installer  # pylint: disable=import-outside-toplevel,import-error
    source, dest = plugin_copy(tmp_path / "1.0"), tmp_path / "home" / "runtime"
    installer.stage(source, dest)
    assert installer.stage(source, dest) == dest
    other = dest.stat().st_uid + 1
    monkeypatch.setattr(installer.os, "getuid", lambda: other)
    with pytest.raises(SystemExit, match="not owned by this user"):
        installer.stage(source, dest)


@pytest.mark.skipif(os.name == "nt", reason="install.sh is Linux's")
def test_install_sh_does_not_record_a_venv_inside_the_project(tmp_path):
    plugin, home, bin_dir, project = (tmp_path / name for name in ("plugin", "home", "bin", "project"))
    for path in (plugin, home, bin_dir, project):
        path.mkdir()
    shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
    (plugin / "requirements.txt").write_bytes(b"example==1.0\n")
    stub = bin_dir / "python3"
    stub.write_text(STUB, encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    config = home / ".config" / "ai-connect"
    config.mkdir(parents=True)
    (config / "config.yaml").touch()
    env = {k: v for k, v in os.environ.items() if k not in ("AI_CONNECT_HOME", "CLAUDE_PROJECT_DIR")}
    env.update(HOME=str(home), PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", STUB=str(stub),
               CALLS=str(tmp_path / "calls"), AI_CONNECT_ALLOW_ROOT="1", AI_CONNECT_VENV=str(project / "venv"))
    for cwd, recorded in ((plugin, True), (project, False)):
        result = subprocess.run(["bash", str(plugin / "install.sh"), "--client"], capture_output=True, text=True,
                                check=False, env=env, cwd=cwd, stdin=subprocess.DEVNULL, timeout=60)
        assert result.returncode == 0, result.stderr
        assert (config / "venv-path").exists() == recorded, result.stderr


@pytest.mark.skipif(os.name != "nt", reason="install.ps1 is Windows'")
def test_install_ps1_hands_the_variables_to_the_elevated_run(tmp_path):
    """Restart-Elevated alone, taken from the script, with Start-Process replaced: nothing is elevated."""
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell found")
    probe = tmp_path / "probe.ps1"
    probe.write_text(
        "param($Script)\n"
        "$ast = [Management.Automation.Language.Parser]::ParseFile($Script, [ref]$null, [ref]$null)\n"
        "$find = { param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and "
        "$n.Name -eq 'Restart-Elevated' }\n"
        "Invoke-Expression $ast.Find($find, $true).Extent.Text\n"
        "function Start-Process { param($FilePath, $Verb, [switch]$Wait, [switch]$PassThru, $ArgumentList)\n"
        "    $ArgumentList | ForEach-Object { [Console]::Out.WriteLine($_) }\n"
        "    [pscustomobject]@{ ExitCode = 0 } }\n"
        "$TaskUser = 'PC\\me'\n"
        "Restart-Elevated @('-Server')\n", encoding="ascii")
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env.update(AI_CONNECT_HOME=str(tmp_path / "a home") + "\\", AI_CONNECT_VENV="relative venv")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                             str(probe), str(PLUGIN / "install.ps1")], capture_output=True, text=True, check=False,
                            env=env, cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    args = result.stdout.splitlines()
    assert args[args.index("-AiConnectHome") + 1] == f'"{tmp_path / "a home"}"'
    assert args[args.index("-AiConnectVenv") + 1].strip('"').endswith("\\relative venv")
    assert Path(args[args.index("-AiConnectVenv") + 1].strip('"')).is_absolute()


@pytest.mark.skipif(os.name != "nt", reason="install.ps1 is Windows'")
def test_install_ps1_says_what_to_close_when_pip_fails(tmp_path):
    """A client install: no tasks are touched. pip is made to fail by a package it cannot find offline."""
    shell = shutil.which("powershell") or shutil.which("pwsh")
    if shell is None:
        pytest.skip("no PowerShell found")
    plugin, profile = tmp_path / "plugin", tmp_path / "profile"
    for path in (plugin, profile):
        path.mkdir()
    install_ps1(plugin)
    (plugin / "requirements.txt").write_bytes(b"no-such-package-clddev-284==1.0\n")
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV", "PSMODULEPATH")}
    env.update(USERPROFILE=str(profile), PIP_NO_INDEX="1", PIP_CONFIG_FILE=os.devnull,
               PIP_DISABLE_PIP_VERSION_CHECK="1")
    result = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                             str(plugin / "install.ps1"), "-Client"], capture_output=True, text=True,
                            check=False, env=env, cwd=str(tmp_path), stdin=subprocess.DEVNULL, timeout=300)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "close every Claude Code session" in result.stdout, result.stdout + result.stderr
    venv = profile / "AppData" / "Local" / "ai-connect" / "venv"
    assert (venv / MARKER).is_file() and not (venv / DIGEST).exists()


def plugin_copy(root: Path) -> Path:
    for relative in ("installer.py", "client/server.py", "tests/test_x.py", "venv/bin/python", "a.log"):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("v1\n", encoding="utf-8")
    return root


def test_stage_copies_the_plugin_and_updates_only_its_own_files(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN))
    import installer  # pylint: disable=import-outside-toplevel,import-error
    source, dest = plugin_copy(tmp_path / "1.0"), tmp_path / "home" / "runtime"
    assert installer.stage(source, dest) == dest
    assert (dest / "client" / "server.py").read_text(encoding="utf-8") == "v1\n"
    assert not (dest / "tests").exists() and not (dest / "venv").exists() and not (dest / "a.log").exists()
    (dest / "mine.txt").write_text("mine\n", encoding="utf-8")
    newer = tmp_path / "1.1"
    (newer / "client").mkdir(parents=True)
    (newer / "client" / "server.py").write_text("v2\n", encoding="utf-8")
    assert installer.stage(newer, dest) == dest
    assert (dest / "client" / "server.py").read_text(encoding="utf-8") == "v2\n"
    assert not (dest / "installer.py").exists()  # the first version's, gone in the second
    assert (dest / "mine.txt").read_text(encoding="utf-8") == "mine\n"
    assert installer.stage(dest, dest) == dest and (dest / "client" / "server.py").is_file()


def test_stage_leaves_a_folder_it_did_not_make_alone(tmp_path, monkeypatch, capsys):
    monkeypatch.syspath_prepend(str(PLUGIN))
    import installer  # pylint: disable=import-outside-toplevel,import-error
    source, dest = plugin_copy(tmp_path / "1.0"), tmp_path / "busy" / "runtime"
    dest.mkdir(parents=True)
    (dest / "installer.py").write_text("theirs\n", encoding="utf-8")
    assert installer.stage(source, dest) == source
    assert [p.name for p in dest.iterdir()] == ["installer.py"]
    assert (dest / "installer.py").read_text(encoding="utf-8") == "theirs\n"
    assert "left alone" in capsys.readouterr().err


def fake_claude_step(tmp_path, monkeypatch):
    """installer.register_claude from a fixture plugin folder: no real `claude`, settings or per-user folder.
    Returns (installer, the plugin folder, the `claude` calls made)."""
    monkeypatch.syspath_prepend(str(PLUGIN))
    import installer  # pylint: disable=import-outside-toplevel,import-error
    source, calls = plugin_copy(tmp_path / "1.0"), []

    def claude(*args):
        calls.append(args[1:])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setenv("AI_CONNECT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(installer, "REPO", source)
    monkeypatch.setattr(installer, "CLAUDE_SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(installer, "_find_claude", lambda: "fake-claude")
    monkeypatch.setattr(installer, "_claude", claude)
    return installer, source, calls


def registered_server(calls) -> Path:
    return Path(next(args for args in calls if args[:2] == ("mcp", "add"))[-1])


def test_claude_step_run_by_hand_registers_the_runtime_copy(tmp_path, monkeypatch):
    installer, _, calls = fake_claude_step(tmp_path, monkeypatch)
    installer.register_claude()
    runtime = tmp_path / "home" / "runtime"
    assert registered_server(calls) == runtime / "client" / "server.py"
    assert (runtime / "client" / "server.py").is_file() and (runtime / installer.RUNTIME_MANIFEST).is_file()


def test_claude_step_leaves_a_runtime_folder_it_did_not_make_alone(tmp_path, monkeypatch):
    installer, source, calls = fake_claude_step(tmp_path, monkeypatch)
    runtime = tmp_path / "home" / "runtime"
    runtime.mkdir(parents=True)
    (runtime / "mine.txt").write_text("mine\n", encoding="utf-8")
    installer.register_claude()
    assert registered_server(calls) == source / "client" / "server.py"
    assert [p.name for p in runtime.iterdir()] == ["mine.txt"]


def test_claude_step_that_cannot_copy_keeps_the_old_registration(tmp_path, monkeypatch):
    installer, _, calls = fake_claude_step(tmp_path, monkeypatch)
    (tmp_path / "home").write_text("a file where the per-user folder goes\n", encoding="utf-8")
    with pytest.raises(OSError):
        installer.register_claude()
    assert not calls


def test_stage_ignores_a_manifest_line_that_points_outside(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN))
    import installer  # pylint: disable=import-outside-toplevel,import-error
    source, dest = plugin_copy(tmp_path / "1.0"), tmp_path / "home" / "runtime"
    installer.stage(source, dest)
    outside = tmp_path / "home" / "keep.txt"
    outside.write_text("mine\n", encoding="utf-8")
    (dest / installer.RUNTIME_MANIFEST).write_text(f"../keep.txt\n{outside}\n\n", encoding="utf-8")
    installer.stage(source, dest)
    assert outside.read_text(encoding="utf-8") == "mine\n"


# ---------------------------------------------------------------- CLDDEV-300


@pytest.mark.skipif(os.name == "nt", reason="install.sh is Linux's; Windows has install.ps1")
def test_install_sh_stops_where_the_config_step_refuses(tmp_path):
    """installer.py config ends non-zero for a listen address the Bridge refuses: nothing after it runs."""
    plugin, home, bin_dir = tmp_path / "plugin", tmp_path / "home", tmp_path / "bin"
    for path in (plugin, home, bin_dir):
        path.mkdir()
    shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
    (plugin / "requirements.txt").write_bytes(b"example==1.0\n")
    stub = bin_dir / "python3"
    stub.write_text(STUB.replace("exit 0\n", 'case "$*" in *"installer.py config"*) exit 1 ;; esac\nexit 0\n'),
                    encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV")}
    env.update(HOME=str(home), PATH=f"{bin_dir}{os.pathsep}{env['PATH']}", STUB=str(stub),
               CALLS=str(tmp_path / "calls"), AI_CONNECT_ALLOW_ROOT="1")
    result = subprocess.run(["bash", str(plugin / "install.sh"), "--client"], capture_output=True, text=True,
                            check=False, env=env, stdin=subprocess.DEVNULL, timeout=60)
    assert result.returncode != 0
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    assert calls[-1].endswith("installer.py config --client")


def uninstall_box(tmp_path, claude_exit: int):
    """A plugin folder, a HOME with an installer venv that cannot run and a runtime copy, and a fake `claude`.
    Returns (argv, env, venv, runtime, the fake's log)."""
    plugin, home, bin_dir = tmp_path / "plugin", tmp_path / "home", tmp_path / "bin"
    for path in (plugin, home, bin_dir):
        path.mkdir()
    for name in ("state_hooks.py", "fs_replace.py"):
        shutil.copy(PLUGIN / name, plugin / name)
    # A test run as root has a HOME that root_policy.py refuses: pass that one check, the rest is real
    (plugin / "root_policy.py").write_text("print('allowed')\n", encoding="utf-8")
    app_home = home.joinpath(*(("AppData", "Local") if os.name == "nt" else (".local", "share")), "ai-connect")
    venv, runtime = app_home / "venv", app_home / "runtime"
    for path in (venv, runtime):
        path.mkdir(parents=True)
    (venv / MARKER).touch()
    (venv / SHARED).touch()
    (venv / DIGEST).touch()
    (runtime / ".ai-connect-runtime").touch()
    log = tmp_path / "claude-calls"
    env = {k: v for k, v in os.environ.items()
           if k.upper() not in ("AI_CONNECT_HOME", "AI_CONNECT_VENV", "CLAUDE_CONFIG_DIR", "PSMODULEPATH", "PATH")}
    env.update(HOME=str(home), USERPROFILE=str(home), HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):],
               CALLS=str(log), PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", AI_CONNECT_ALLOW_ROOT="1")
    if os.name == "nt":
        (bin_dir / "claude.cmd").write_text(f'@echo off\r\n>>"%CALLS%" echo %*\r\nexit /b {claude_exit}\r\n',
                                            encoding="utf-8")
        shell = shutil.which("powershell") or shutil.which("pwsh")
        if shell is None:
            pytest.skip("no PowerShell found")
        install_ps1(plugin)
        # Functions win over cmdlets: this machine's own tasks and firewall are neither read nor touched
        line = ("function Get-ScheduledTask {}; function Get-NetFirewallRule {}; "
                "function Stop-ScheduledTask { exit 90 }; function Unregister-ScheduledTask { exit 91 }; "
                "function Remove-NetFirewallRule { exit 92 }; function Start-Process { exit 93 }; "
                "function Read-Host { param($Prompt) if ($Prompt -like 'Really*') { 'y' } else { 'n' } }; "
                f"& '{plugin / 'install.ps1'}' -Uninstall; exit $LASTEXITCODE")
        argv = [shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", line]
    else:
        stand_in = bin_dir / "claude"
        stand_in.write_text(f'#!/bin/sh\necho "$*" >> "$CALLS"\nexit {claude_exit}\n', encoding="utf-8",
                            newline="\n")
        stand_in.chmod(0o755)
        shutil.copy(PLUGIN / "install.sh", plugin / "install.sh")
        argv = ["bash", str(plugin / "install.sh"), "--uninstall"]
    return argv, env, venv, runtime, log


@pytest.mark.skipif(os.name != "nt" and any(os.path.exists(f"/etc/systemd/system/{unit}.service")
                                            for unit in ("ai-connect", "ai-connect-mcp")),
                    reason="this machine has AI-Connect units, which --uninstall would remove")
@pytest.mark.parametrize("claude_exit", [0, 1])
def test_uninstall_without_a_venv_still_unregisters_and_releases_it(tmp_path, claude_exit):
    """No venv to run installer.py with: Claude Code's CLI removes the MCP server. Once it has, nothing says the
    installer uses the venv or the runtime copy (deploy uninstall --purge); while it has not, both still do."""
    argv, env, venv, runtime, log = uninstall_box(tmp_path, claude_exit)
    result = subprocess.run(argv, capture_output=True, text=True, check=False, env=env, cwd=str(tmp_path),
                            input="y\nn\n", timeout=300)
    assert result.returncode == 0, result.stdout + result.stderr
    assert log.read_text(encoding="utf-8").split() == ["mcp", "remove", "-s", "user", "ai-connect"]
    removed = claude_exit == 0
    assert ("was not unregistered" in result.stdout) != removed, result.stdout
    assert (venv / MARKER).exists() != removed
    assert not (venv / SHARED).exists() and (venv / DIGEST).exists()
    assert (runtime / ".ai-connect-runtime").exists()
    assert (runtime / ".ai-connect-uninstalled").exists() == removed


@pytest.mark.skipif(os.name != "nt" and any(os.path.exists(f"/etc/systemd/system/{unit}.service")
                                            for unit in ("ai-connect", "ai-connect-mcp")),
                    reason="this machine has AI-Connect units, which --uninstall would remove")
@pytest.mark.parametrize("unregister_exit", [0, 3, 1])
def test_uninstall_keeps_the_venv_held_while_the_server_may_be_registered(tmp_path, unregister_exit):
    """installer.py unregister exits 3 when it found no Claude Code CLI: the uninstall goes on, and the venv and the
    runtime copy stay marked as in use. Any other failure still ends it."""
    argv, env, venv_dir, runtime, _ = uninstall_box(tmp_path, 0)
    venv.create(venv_dir, symlinks=os.name != "nt")
    (tmp_path / "plugin" / "installer.py").write_text(f"raise SystemExit({unregister_exit})\n", encoding="utf-8")
    result = subprocess.run(argv, capture_output=True, text=True, check=False, env=env, cwd=str(tmp_path),
                            input="y\nn\n", timeout=300)
    assert (result.returncode == 0) == (unregister_exit != 1), result.stdout + result.stderr
    released = unregister_exit == 0
    assert (venv_dir / MARKER).exists() != released
    assert (runtime / ".ai-connect-uninstalled").exists() == released


def test_stage_takes_back_a_released_runtime(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN))
    import installer  # pylint: disable=import-outside-toplevel,import-error
    source, dest = plugin_copy(tmp_path / "1.0"), tmp_path / "home" / "runtime"
    installer.stage(source, dest)
    (dest / installer.RUNTIME_RELEASED).touch()
    installer.stage(source, dest)
    assert not (dest / installer.RUNTIME_RELEASED).exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows ACLs")
@pytest.mark.parametrize(("kind", "extra", "restricted"), [
    ("venv", [], True),
    ("venv", ["Lib/x.py", "Scripts/python.exe", "Include/a.h", ".gitignore", "share/x"], True),
    ("venv", ["pyvenv.cfg", "Lib/x.py", ".lock", "CACHEDIR.TAG", ".gitignore"], True),  # as uv makes one
    ("venv", ["their-project/readme.txt"], False),
    ("venv", ["notes.txt"], False),
    ("runtime", ["installer.py", "client/server.py", "__pycache__/a.pyc", "a.py.install-part"], True),
    ("runtime", ["theirs.txt"], False),
])
def test_a_marked_folder_with_other_things_in_it_keeps_its_permissions(tmp_path, monkeypatch, kind, extra,
                                                                      restricted):
    """0.2.29 marked folders that were there before: only one holding nothing but ai-connect's is restricted."""
    monkeypatch.syspath_prepend(str(PLUGIN / "deploy"))
    import deploy_core  # pylint: disable=import-outside-toplevel,import-error
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "profile"))
    folder = tmp_path / "old"
    folder.mkdir()
    subprocess.run(["icacls", str(folder), "/grant", "*S-1-5-11:(OI)(CI)(M)"], check=True, capture_output=True)
    for relative in extra:
        (folder / relative).parent.mkdir(parents=True, exist_ok=True)
        (folder / relative).write_text("x\n", encoding="utf-8")
    if kind == "venv":
        check = deploy_core.VENV_CHECK
        (folder / MARKER).touch()
    else:
        check = {"Marks": ".ai-connect-runtime", "Manifest": ".ai-connect-runtime", "Items": "client",
                 "Holds": ".ai-connect-*,__pycache__,*.install-part,desktop.ini"}
        (folder / ".ai-connect-runtime").write_text("installer.py\nclient/server.py\n", encoding="utf-8")

    def acl() -> str:
        return subprocess.run(["icacls", str(folder)], check=True, capture_output=True, text=True).stdout

    before = acl()
    if restricted:
        deploy_core.secure_folder(folder, check)
        assert "Authenticated Users" not in acl() and "(I)" not in acl()
    else:
        with pytest.raises(deploy_core.Failure, match="changed by another account"):
            deploy_core.secure_folder(folder, check)
        assert acl() == before


def test_the_installer_and_deploy_name_the_same_venv_contents(monkeypatch):
    monkeypatch.syspath_prepend(str(PLUGIN / "deploy"))
    import deploy_core  # pylint: disable=import-outside-toplevel,import-error
    assert f"Holds = '{deploy_core.VENV_CHECK['Holds']}'" in (PLUGIN / "install.ps1").read_text(encoding="utf-8")
