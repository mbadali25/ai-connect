"""The guard that keeps tests off this machine's real AI Connect files, proved against a fake home.

A test once patched installer.CONFIG_PATH and still wrote the live config.yaml, because the
writer's default argument was bound at import.
"""
import inspect
import os
import subprocess
import sys
from pathlib import Path

import pytest

import config_loader
import homeguard
import installer

WRITES = {
    "open": "open(target, 'w').write('x')",
    "append": "open(target, 'a').write('x')",
    "os-open": "os.open(target, os.O_WRONLY | os.O_CREAT)",
    "replace": "os.replace(elsewhere, target)",
    "remove": "os.remove(target)",
    "rmtree": "shutil.rmtree(os.path.dirname(target))",
    "mkdir": "os.mkdir(os.path.join(os.path.dirname(target), 'new'))",
    "sqlite": "sqlite3.connect(os.path.join(os.path.dirname(target), 'messages.db'))",
}


def _child(tmp_path: Path, code: str) -> tuple[subprocess.CompletedProcess, str, Path]:
    """code in a Python whose protected directory is a fake home's, never the real one."""
    state = tmp_path / "home" / ".config" / "ai-connect"
    state.mkdir(parents=True)
    target = state / "config.yaml"
    target.write_text("kept\n", encoding="utf-8")
    elsewhere = tmp_path / "other.yaml"
    elsewhere.write_text("new\n", encoding="utf-8")
    mark = tmp_path / "refused"
    env = dict(os.environ, **{homeguard.DIRS_ENV: str(state), homeguard.MARK_ENV: str(mark)})
    head = f"import os, shutil, sqlite3\ntarget, elsewhere = {str(target)!r}, {str(elsewhere)!r}\n"
    result = subprocess.run([sys.executable, "-c", head + code], env=env, capture_output=True, text=True,
                            check=False, stdin=subprocess.DEVNULL, timeout=60)
    return result, mark.read_text(encoding="utf-8") if mark.exists() else "", target


@pytest.mark.parametrize("how", list(WRITES))
def test_a_write_under_a_protected_home_is_refused_and_noted(tmp_path, how):
    result, noted, target = _child(tmp_path, WRITES[how])
    assert result.returncode != 0 and "test home guard" in result.stderr
    assert noted.strip()
    assert target.read_text(encoding="utf-8") == "kept\n" and sorted(os.listdir(target.parent)) == ["config.yaml"]


def test_a_swallowed_refusal_is_still_noted(tmp_path):
    result, noted, _ = _child(tmp_path, "try:\n    open(target, 'w')\nexcept OSError:\n    pass\n")
    assert result.returncode == 0 and "config.yaml" in noted


def test_reading_and_writing_elsewhere_are_allowed(tmp_path):
    result, noted, _ = _child(tmp_path, "open(target).read()\nopen(elsewhere, 'w').write('y')\n")
    assert result.returncode == 0 and noted == ""


def test_this_run_protects_the_real_directories():
    for top in homeguard.real_dirs():
        assert os.path.normcase(os.path.abspath(top)) in homeguard.protected()


def test_a_patched_config_path_moves_the_writers_that_default_to_it(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    monkeypatch.setattr(installer, "CONFIG_PATH", path)
    config = installer._example()  # pylint: disable=protected-access
    config["auth"] = {"peers": {}}
    installer._save_config(config)  # pylint: disable=protected-access
    assert path.is_file()
    installer.add_peer("desk")
    installer.revoke_peer("desk")


def test_no_function_binds_a_real_state_path_as_a_default():
    """A default is bound at import, so patching the constant would not move it."""
    import join_codes  # pylint: disable=import-outside-toplevel
    from server import main, message_store, websocket_server  # pylint: disable=import-outside-toplevel

    real = {str(config_loader.CONFIG_PATH), message_store.DEFAULT_DB_PATH}
    modules = [config_loader, installer, join_codes, main, message_store, websocket_server]
    functions = [f for module in modules for _, f in inspect.getmembers(module, inspect.isfunction)]
    functions += [f for module in modules for _, cls in inspect.getmembers(module, inspect.isclass)
                  for _, f in inspect.getmembers(cls, inspect.isfunction)]
    bound = [f.__qualname__ for f in functions for p in inspect.signature(f).parameters.values()
             if p.default is not p.empty and isinstance(p.default, (str, Path)) and str(p.default) in real]
    assert not bound
