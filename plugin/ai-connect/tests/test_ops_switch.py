"""docs/setup/switch-marketplace.sh and .ps1 on a machine already on ai-connect@ai-connect (an upgrade), and the
config backup.

Everything runs against a throwaway home, a stand-in `claude` that only records what it was asked and a stand-in
client installer. Nothing is installed, registered or started. On Windows the scheduled-task lookup is replaced by a
function, so this machine's own tasks are never read.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "docs" / "setup"
SECRET = "not-a-real-token-4f1c"
WINDOWS = os.name == "nt"
UNITS = ("/etc/systemd/system/ai-connect.service", "/etc/systemd/system/ai-connect-mcp.service")

REMOVE = "plugin marketplace remove ai-connect"
ADD = "plugin marketplace add mbadali25/ai-connect"
INSTALL = "plugin install ai-connect@ai-connect"


def shells():
    if not WINDOWS:
        return ["sh"]
    return [name for name in ("pwsh", "powershell") if shutil.which(name)]


@pytest.fixture(params=shells())
def box(request, tmp_path):
    if request.param == "sh" and any(os.path.exists(u) for u in UNITS):
        pytest.skip("this machine has AI-Connect units, which install.sh --client tests must not see")
    return Box(tmp_path, request.param)


class Box:
    def __init__(self, root: Path, shell: str):
        self.shell = shell
        self.home, self.bin, self.calls = root / "home", root / "bin", root / "calls"
        self.plugin = self.home / ".claude" / "plugins" / "cache" / "ai-connect" / "ai-connect" / "0.2.27"
        self.config = self.home / ".config" / "ai-connect" / "config.yaml"
        for path in (self.bin, self.plugin, self.config.parent):
            path.mkdir(parents=True)
        self.config.write_text(f"client:\n  token: {SECRET}\n", encoding="utf-8")
        self.installed("ai-connect@ai-connect")
        (self.plugin.parents[3] / "known_marketplaces.json").write_text('{"ai-connect": {}}', encoding="utf-8")
        if shell == "sh":
            self.stub(self.bin / "claude", '#!/bin/sh\necho "$*" >> "$CALLS"\n'
                                           'case "$*" in "$FAIL_ON"*) exit 1 ;; esac\nexit 0\n')
            self.stub(self.plugin / "install.sh", '#!/bin/sh\necho "installer $*" >> "$CALLS"\n')
        else:
            self.stub(self.bin / "claude.cmd", '@echo off\n>>"%CALLS%" echo %*\n'
                                               'if "%*"=="%FAIL_ON%" exit /b 1\nexit /b 0\n')
            self.stub(self.plugin / "install.cmd", '@echo off\n>>"%CALLS%" echo installer %*\nexit /b 0\n')
            self.stub(self.bin / "py.cmd", "@exit /b 0\n")

    @staticmethod
    def stub(path: Path, body: str):
        path.write_text(body, encoding="utf-8", newline="\r\n" if path.suffix == ".cmd" else "\n")
        path.chmod(0o755)

    def installed(self, *ids):
        entries = {i: [{"scope": "user", "installPath": str(self.plugin)}] for i in ids}
        (self.plugin.parents[3] / "installed_plugins.json").write_text(
            json.dumps({"plugins": entries}), encoding="utf-8")

    def run(self, *args, tasks=False, fail_on="never", claude_dir=None, cwd=None, **extra):
        """claude_dir is given to the script as typed, from cwd. PowerShell gets there with Set-Location, so that its
        location and the process's folder (which .NET resolves against) differ, as in an interactive session."""
        drop = ("CLAUDE_CONFIG_DIR", "AI_CONNECT_HOME", "AI_CONNECT_VENV")
        env = {k: v for k, v in os.environ.items() if k.upper() not in drop + ("PATH",)}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), CALLS=str(self.calls), FAIL_ON=fail_on,
                   PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", **extra)
        if self.shell == "sh":
            chosen = ["--claude-dir", claude_dir] if claude_dir else []
            command = ["bash", str(SCRIPTS / "switch-marketplace.sh"), *args, *chosen]
        else:
            flags = {"--dry-run": "-DryRun", "--run-installer": "-RunInstaller"}
            line = (f"function schtasks.exe {{ $global:LASTEXITCODE = {0 if tasks else 1} }}; "
                    f"& '{SCRIPTS / 'switch-marketplace.ps1'}' {' '.join(flags[a] for a in args)}"
                    + (f" -ClaudeDir '{claude_dir}'" if claude_dir else "") + "; exit $LASTEXITCODE")
            if claude_dir and claude_dir.startswith("~"):
                # Never go on where "~" would be the real home
                line = ("if ($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath('~') "
                        f"-ne '{self.home}') {{ exit 99 }}; " + line)
            if cwd:
                line = f"Set-Location -LiteralPath '{cwd}'; " + line
            command = [shutil.which(self.shell), "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", line]
        result = subprocess.run(command, capture_output=True, text=True, check=False, env=env,
                                cwd=cwd if self.shell == "sh" else self.home.parent,
                                stdin=subprocess.DEVNULL, timeout=120)
        result.all = result.stdout + result.stderr
        assert SECRET not in result.all
        return result

    def done(self):
        if not self.calls.exists():
            return []
        return [line.strip() for line in self.calls.read_text(encoding="utf-8").splitlines()]

    def backup(self):
        folders = list((self.home / ".claude" / "backups").glob("ai-connect-switch-*"))
        assert len(folders) == 1
        return folders[0]

    def installer_call(self):
        return "installer --client" if self.shell == "sh" else "installer -Client"


def test_an_upgrade_reinstalls_and_runs_the_client_installer_only(box):
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done() == [REMOVE, ADD, INSTALL, box.installer_call()]
    assert box.config.read_text(encoding="utf-8") == f"client:\n  token: {SECRET}\n"


@pytest.mark.parametrize("typed", ["rel/alt", "~/alt"] + (["~\\alt", ".\\rel\\alt"] if WINDOWS else []))
def test_a_relative_or_home_claude_dir_is_used_where_it_points(box, typed):
    work = box.home.parent / "work"
    work.mkdir()
    target = box.home / "alt" if typed.startswith("~") else work / "rel" / "alt"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(box.home / ".claude", target)
    box.plugin = target / box.plugin.relative_to(box.home / ".claude")
    box.installed("ai-connect@ai-connect")
    seen = box.home.parent / "config-dirs"
    if box.shell == "sh":
        box.stub(box.bin / "claude", '#!/bin/sh\necho "$*" >> "$CALLS"\n'
                                     f'echo "$CLAUDE_CONFIG_DIR" >> "{seen}"\n'
                                     'case "$*" in "$FAIL_ON"*) exit 1 ;; esac\nexit 0\n')
    else:
        box.stub(box.bin / "claude.cmd", '@echo off\n>>"%CALLS%" echo %*\n'
                                         f'>>"{seen}" echo %CLAUDE_CONFIG_DIR%\n'
                                         'if "%*"=="%FAIL_ON%" exit /b 1\nexit /b 0\n')
    # The last step fails, so that the source kept for a rerun is still there to be found
    result = box.run(fail_on=INSTALL, claude_dir=typed, cwd=work)
    assert result.returncode == 1, result.all
    assert box.done() == [REMOVE, ADD, INSTALL], result.all
    assert (target / "backups" / "ai-connect-pending-source.json").read_text(encoding="utf-8") == '{"ai-connect": {}}'
    assert list((target / "backups").glob("ai-connect-switch-*/installed_plugins.json"))
    given = seen.read_text(encoding="utf-8").splitlines()
    assert len(given) == 3 and all(Path(g.strip()).is_absolute() and Path(g.strip()).samefile(target) for g in given)


def test_an_upgrade_from_a_half_done_switch_removes_the_old_plugin_last(box):
    box.installed("ai-connect@ai-connect", "ai-connect@useful-claude-add-ons")
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done() == [REMOVE, ADD, INSTALL, "plugin uninstall ai-connect@useful-claude-add-ons",
                          box.installer_call()]


def test_the_config_is_backed_up_for_its_owner_alone(box):
    assert box.run().returncode == 0
    copy = box.backup() / "ai-connect-config.yaml"
    assert copy.read_bytes() == box.config.read_bytes()
    if WINDOWS:
        acl = subprocess.run(["icacls", str(copy)], capture_output=True, text=True, check=True).stdout
        entries = [line for line in acl.splitlines() if ":(" in line]
        assert len(entries) == 1 and os.environ["USERNAME"].lower() in entries[0].lower(), acl
    else:
        assert stat.S_IMODE(copy.stat().st_mode) == 0o600
        assert stat.S_IMODE(box.backup().stat().st_mode) == 0o700


def test_a_dry_run_changes_nothing(box):
    result = box.run("--dry-run")
    assert result.returncode == 0, result.all
    assert box.done() == []
    assert not (box.home / ".claude" / "backups").exists()
    assert "marketplace remove ai-connect" in result.all


def assert_server_left_alone(box, result):
    assert result.returncode == 0, result.all
    assert box.done() == [REMOVE, ADD, INSTALL]
    assert "were not touched" in result.all


def test_a_deploy_install_gets_no_installer(box):
    app = "AppData/Local/ai-connect/app" if WINDOWS else ".local/share/ai-connect/app"
    (box.home / app).mkdir(parents=True)
    result = box.run()
    assert_server_left_alone(box, result)
    assert "same deploy command" in result.all


@pytest.mark.skipif(not WINDOWS, reason="systemd units cannot be faked without writing to /etc")
def test_a_bridge_host_gets_no_installer(box):
    result = box.run(tasks=True)
    assert_server_left_alone(box, result)
    assert ".\\install.cmd -Client" in result.all


@pytest.mark.skipif(not WINDOWS, reason="systemd units cannot be faked without writing to /etc")
def test_run_installer_is_refused_on_a_bridge_host(box):
    result = box.run("--run-installer", tasks=True)
    assert result.returncode == 1, result.all
    assert box.done() == []


def test_without_a_config_the_installer_is_left_to_the_user(box):
    box.config.unlink()
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done() == [REMOVE, ADD, INSTALL]


def test_a_failed_add_after_the_removal_says_how_to_recover(box):
    result = box.run(fail_on=ADD)
    assert result.returncode == 1, result.all
    assert box.done() == [REMOVE, ADD]
    assert "If the plugin is missing" in result.all and INSTALL in result.all


def test_a_missing_installer_says_how_to_recover(box):
    (box.plugin / ("install.cmd" if WINDOWS else "install.sh")).unlink()
    result = box.run()
    assert result.returncode == 1, result.all
    assert "If the plugin is missing" in result.all


OLD_ID = "ai-connect@useful-claude-add-ons"


def assert_no_way_back_offered(result):
    assert f"plugin install {OLD_ID}" not in result.all
    assert "marketplace add mbadali25/useful-claude-add-ons" not in result.all


def test_a_rerun_after_a_failed_upgrade_offers_no_old_plugin(box):
    assert box.run(fail_on=INSTALL).returncode == 1
    # What the removal leaves: neither plugin, no marketplace entry
    box.installed()
    (box.plugin.parents[3] / "known_marketplaces.json").write_text("{}", encoding="utf-8")
    box.calls.unlink()
    result = box.run(fail_on=INSTALL)
    assert result.returncode == 1, result.all
    assert box.done() == [ADD, INSTALL]
    assert "If the plugin is missing" in result.all
    assert "no going back" not in result.all
    assert_no_way_back_offered(result)


def test_a_switch_says_the_old_plugin_cannot_be_installed_again(box):
    box.installed(OLD_ID)
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done() == [INSTALL, f"plugin uninstall {OLD_ID}"]
    assert "no longer ships ai-connect" in result.all
    assert_no_way_back_offered(result)


def test_the_recovery_text_offers_this_clone(box):
    result = box.run(fail_on=ADD)
    assert result.returncode == 1, result.all
    assert "check that git can read" in result.all and "repo is private" not in result.all
    assert f"plugin marketplace add '{REPO}'" in result.all


def added_from(box, source):
    (box.plugin.parents[3] / "known_marketplaces.json").write_text(
        json.dumps({"ai-connect": {"source": source}}), encoding="utf-8")


def local_clone(root):
    (root / "clone" / ".claude-plugin").mkdir(parents=True)
    (root / "clone" / ".claude-plugin" / "marketplace.json").write_text("{}", encoding="utf-8")
    return root / "clone"


def test_an_upgrade_adds_the_local_clone_it_was_added_from(box, tmp_path):
    clone = local_clone(tmp_path)
    added_from(box, {"source": "directory", "path": str(clone)})
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done()[:3] == [REMOVE, f"plugin marketplace add {clone}", INSTALL]


@pytest.mark.parametrize("source", [{"source": "directory", "path": "gone"}, {"source": "something-new"}])
def test_a_source_that_cannot_be_added_again_stops_before_the_removal(box, tmp_path, source):
    if "path" in source:
        source = {**source, "path": str(tmp_path / source["path"])}
    added_from(box, source)
    result = box.run()
    assert result.returncode == 1, result.all
    assert "Nothing was changed" in result.all
    assert box.done() == []


def test_a_sign_in_in_the_source_url_is_not_printed(box):
    added_from(box, {"source": "git", "url": "https://someone:hunter2@example.invalid/m.git"})
    result = box.run("--dry-run")
    assert result.returncode == 0, result.all
    assert "https://***@example.invalid/m.git" in result.all
    assert "hunter2" not in result.all


def test_a_deploy_install_under_ai_connect_home_gets_no_installer(box, tmp_path):
    (tmp_path / "moved" / "app").mkdir(parents=True)
    result = box.run(AI_CONNECT_HOME=str(tmp_path / "moved"))
    assert_server_left_alone(box, result)
    assert "same deploy command" in result.all


@pytest.mark.skipif(WINDOWS, reason="only the .sh has --help")
def test_help_prints_the_header_and_no_code(box):
    result = box.run("--help")
    assert result.returncode == 0, result.all
    assert "--claude-dir DIR" in result.stdout and "bash 3.2" in result.stdout
    assert "set -eu" not in result.stdout


@pytest.mark.skipif(not WINDOWS, reason="only install.ps1 wants the system Python beside a working venv")
def test_an_old_system_python_is_refused_even_with_a_working_venv(box, tmp_path):
    venv = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=120)
    box.stub(box.bin / "py.cmd", "@exit /b 1\n")
    result = box.run(AI_CONNECT_VENV=str(venv))
    assert result.returncode == 1, result.all
    assert "Nothing was changed" in result.all
    assert box.done() == []


def test_the_entry_scripts_are_executable_in_git():
    paths = ["docs/setup/switch-marketplace.sh", "plugin/ai-connect/install.sh", "plugin/ai-connect/hooks/watch.sh"]
    listed = subprocess.run(["git", "-C", str(REPO), "ls-files", "-s", "--", *paths],
                            capture_output=True, text=True, check=False)
    if listed.returncode != 0 or not listed.stdout:
        pytest.skip("not a git checkout")
    assert [line.split()[0] for line in listed.stdout.splitlines()] == ["100755"] * len(paths)


@pytest.mark.parametrize("url, hidden, leaks", [
    ("https://someone:hun@ter2@example.invalid/m.git", "https://***@example.invalid/m.git", ["ter2"]),
    ("https://someone:hun/ter2@example.invalid/m.git", "https://***@example.invalid/m.git", ["ter2"]),
    ("https://example.invalid/m.git?token=hunter2", "https://example.invalid/m.git?***", ["hunter2"]),
    ("https://someone:hun?ter2@example.invalid/m.git", "https://***", ["hun?", "ter2"]),
    ("oauth2:hunter2@example.invalid:team/m.git", "***@example.invalid:team/m.git", ["hunter2"]),
])
def test_no_part_of_a_secret_is_printed_and_no_dead_command_is_offered(box, url, hidden, leaks):
    added_from(box, {"source": "git", "url": url})
    result = box.run("--dry-run")
    assert result.returncode == 0, result.all
    assert hidden in result.all and "no add command is printed" in result.all
    assert not [part for part in leaks if part in result.all]
    assert "only if it is not added" not in result.all


@pytest.mark.parametrize("url", ["git@example.invalid:team/m.git", "https://example.invalid/m.git"])
def test_a_source_without_a_secret_is_printed_quoted(box, url):
    added_from(box, {"source": "git", "url": url, "ref": "it's$(x)"})
    result = box.run("--dry-run")
    assert result.returncode == 0, result.all
    doubled = "'\\''" if box.shell == "sh" else "''"
    assert f"plugin marketplace add '{url}#it{doubled}s$(x)'" in result.all


@pytest.mark.parametrize("url, added", [
    ("https://example.invalid/team/m", "https://example.invalid/team/m.git"),
    ("https://example.invalid/org/_git/m", "https://example.invalid/org/_git/m"),
])
def test_a_git_url_without_the_suffix_is_added_as_a_repository(box, url, added):
    added_from(box, {"source": "git", "url": url})
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done()[1] == f"plugin marketplace add {added}"


def pending(box):
    return box.home / ".claude" / "backups" / "ai-connect-pending-source.json"


def test_a_rerun_after_a_failed_add_uses_the_same_source(box, tmp_path):
    clone = local_clone(tmp_path)
    added_from(box, {"source": "directory", "path": str(clone)})
    add = f"plugin marketplace add {clone}"
    assert box.run(fail_on=add).returncode == 1
    assert pending(box).exists()
    if WINDOWS:
        acl = subprocess.run(["icacls", str(pending(box))], capture_output=True, text=True, check=True).stdout
        entries = [line for line in acl.splitlines() if ":(" in line]
        assert len(entries) == 1 and os.environ["USERNAME"].lower() in entries[0].lower(), acl
    else:
        assert stat.S_IMODE(pending(box).stat().st_mode) == 0o600
    # What the removal leaves; the stand-in's install records the plugin again, as claude does
    listed = box.plugin.parents[3] / "installed_plugins.json"
    saved = tmp_path / "installed.saved"
    shutil.copy(listed, saved)
    box.installed()
    (box.plugin.parents[3] / "known_marketplaces.json").write_text("{}", encoding="utf-8")
    if box.shell == "sh":
        box.stub(box.bin / "claude", '#!/bin/sh\necho "$*" >> "$CALLS"\n'
                                     f'case "$*" in "plugin install"*) cp "{saved}" "{listed}" ;; esac\n')
    else:
        box.stub(box.bin / "claude.cmd", '@echo off\n>>"%CALLS%" echo %*\n'
                                         f'if "%2"=="install" copy /y "{saved}" "{listed}" >nul\nexit /b 0\n')
    box.calls.unlink()
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done()[:2] == [add, INSTALL]
    assert box.done()[2:] == [box.installer_call()]
    assert not pending(box).exists()


def test_a_failed_add_of_a_source_with_a_token_says_to_rerun(box):
    added_from(box, {"source": "git", "url": "https://example.invalid/m.git?token=hunter2"})
    # The install fails, not the add: a .cmd stand-in cannot compare the add's quoted argument
    if box.shell != "sh":
        box.stub(box.bin / "claude.cmd", '@echo off\nif "%2"=="install" exit /b 1\nexit /b 0\n')
    result = box.run(fail_on=INSTALL)
    assert result.returncode == 1, result.all
    assert "run this script again" in result.all and "hunter2" not in result.all


def test_a_dry_run_names_no_old_installer_path_and_warns_about_options(box):
    result = box.run("--dry-run")
    assert result.returncode == 0, result.all
    assert "<new version>" in result.all and "0.2.27" not in result.all
    assert "deletes the plugin's saved options" in result.all
    assert not pending(box).exists()


def test_a_run_ends_with_the_installed_version(box):
    result = box.run()
    assert result.returncode == 0, result.all
    assert result.stdout.rstrip().endswith("Success: ai-connect@ai-connect 0.2.27 is installed.")
    assert "git ls-remote git@github.com:mbadali25/ai-connect.git" in result.all


def test_a_version_other_than_the_marketplace_one_is_flagged(box, tmp_path):
    clone = local_clone(tmp_path)
    (clone / ".claude-plugin" / "marketplace.json").write_text(
        json.dumps({"plugins": [{"name": "ai-connect", "version": "9.9.9"}]}), encoding="utf-8")
    (box.plugin.parents[3] / "known_marketplaces.json").write_text(json.dumps(
        {"ai-connect": {"source": {"source": "directory", "path": str(clone)}, "installLocation": str(clone)}}),
        encoding="utf-8")
    result = box.run()
    assert result.returncode == 0, result.all
    assert "the marketplace ships 9.9.9" in result.all and "Success:" not in result.all


@pytest.mark.skipif(not WINDOWS, reason="only Windows runs claude through a .cmd shim")
@pytest.mark.parametrize("folder", ["bin", "b in"])
def test_an_ampersand_in_the_url_is_not_run_by_the_cmd_shim(box, folder):
    box.bin = box.bin.rename(box.bin.parent / folder)
    box.stub(box.bin / "claude.cmd", '@echo off\n>>"%CALLS%" echo %*\nexit /b 0\n')
    url = "https://example.invalid/m.git?a=1&echo.>injected"
    added_from(box, {"source": "git", "url": url})
    result = box.run()
    assert result.returncode == 0, result.all
    assert box.done()[1] == f'plugin marketplace add "{url}"'
    assert not list(Path.cwd().glob("injected*"))


@pytest.mark.skipif(not WINDOWS, reason="only Windows runs claude through a .cmd shim")
def test_a_source_cmd_would_expand_stops_before_the_removal(box):
    added_from(box, {"source": "git", "url": "https://example.invalid/%USERNAME%.git"})
    result = box.run()
    assert result.returncode == 1, result.all
    assert "Nothing was changed" in result.all
    assert box.done() == []


GIT_BASH = r"C:\Program Files\Git\bin\bash.exe"


@pytest.mark.skipif(not (os.path.isfile(GIT_BASH) if WINDOWS else shutil.which("bash")), reason="needs bash")
@pytest.mark.parametrize("style", ["back", "forward"])
def test_a_windows_path_is_absolute_in_git_bash_only(tmp_path, style):
    """CLDDEV-300: C:\\dir was taken as relative and put under the current folder. Off Windows such a name is
    relative, as before."""
    home, bin_dir, work = tmp_path / "home", tmp_path / "bin", tmp_path / "work"
    for path in (home / ".config" / "ai-connect", bin_dir, work):
        path.mkdir(parents=True)
    (home / ".config" / "ai-connect" / "config.yaml").touch()
    claude = bin_dir / "claude"
    claude.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
    claude.chmod(0o755)
    chosen = str(tmp_path / "alt") if WINDOWS else "C:\\alt"
    if style == "forward":
        chosen = chosen.replace("\\", "/")
    env = {k: v for k, v in os.environ.items() if k.upper() not in ("CLAUDE_CONFIG_DIR", "AI_CONNECT_HOME", "PATH")}
    env.update(HOME=str(home), USERPROFILE=str(home), PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    result = subprocess.run([GIT_BASH if WINDOWS else "bash", str(SCRIPTS / "switch-marketplace.sh"), "--dry-run",
                             "--claude-dir", chosen], capture_output=True, text=True, check=False, env=env,
                            cwd=work, stdin=subprocess.DEVNULL, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    shown = next(line for line in result.stdout.splitlines() if line.startswith("Claude Code folder: "))
    folder = shown.removeprefix("Claude Code folder: ")
    if WINDOWS:
        assert folder == chosen
    else:
        assert folder.endswith(f"/work/{chosen}") and folder != chosen
