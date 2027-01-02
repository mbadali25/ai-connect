"""Test home guard: no test may write under this machine's real AI Connect directories.

A test once wrote its fixture over the live ~/.config/ai-connect/config.yaml and cut every
peer off. An audit hook now refuses a write, rename, delete, chmod or sqlite open under
~/.config/ai-connect or %LOCALAPPDATA%\\ai-connect, and notes it in the file
$AI_CONNECT_HOMEGUARD_MARK names, so the test fails even when the code swallows the error.

The protected directories are resolved once, from the environment pytest started in, and
handed on in $AI_CONNECT_HOMEGUARD_DIRS: a child given a fake HOME still protects the real
one. conftest.py loads this in the pytest process and netguard's sitecustomize.py in every
Python a test starts. It does not see writes by a shell script; snapshot() covers those
for the files that matter. Stdlib only.
"""
import errno
import os
import sys
from pathlib import Path

DIRS_ENV = "AI_CONNECT_HOMEGUARD_DIRS"
MARK_ENV = "AI_CONNECT_HOMEGUARD_MARK"
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
# event -> which of its arguments are paths that get changed
_EVENTS = {"os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.chmod": (0,), "os.chown": (0,),
           "os.truncate": (0,), "os.utime": (0,), "os.rename": (0, 1), "os.link": (1,), "os.symlink": (1,),
           "shutil.rmtree": (0,), "sqlite3.connect": (0,)}
_protected: list[str] = []


def _norm(path) -> str:
    return os.path.normcase(os.path.abspath(os.fsdecode(path)))


def real_dirs() -> list[str]:
    """This machine's AI Connect directories, from the current environment."""
    found = [os.path.join(str(Path.home()), ".config", "ai-connect")]
    if os.environ.get("LOCALAPPDATA"):
        found.append(os.path.join(os.environ["LOCALAPPDATA"], "ai-connect"))
    return found


def _refused(path) -> bool:
    if not isinstance(path, (str, bytes, os.PathLike)):
        return False  # a file descriptor, or nothing
    name = _norm(path)
    return any(name == top or name.startswith(top + os.sep) for top in _protected)


def _hook(event: str, args: tuple) -> None:
    if event == "open":
        path, mode, flags = (tuple(args) + (None, None, None))[:3]
        writes = any(c in mode for c in "wax+") if isinstance(mode, str) else bool((flags or 0) & _WRITE_FLAGS)
        paths = (path,) if writes else ()
    elif event in _EVENTS:
        paths = tuple(args[i] for i in _EVENTS[event] if i < len(args))
    else:
        return
    for path in paths:
        if _refused(path):
            what = f"{event} {os.fsdecode(path)}"
            mark = os.environ.get(MARK_ENV)
            if mark:
                with open(mark, "a", encoding="utf-8") as fh:
                    fh.write(what + "\n")
            raise PermissionError(errno.EACCES, f"test home guard: {what} is this machine's real AI Connect state")


def install() -> None:
    """Guard this process. Sets $AI_CONNECT_HOMEGUARD_DIRS for its children unless a parent already did."""
    if _protected:
        return
    dirs = os.environ.setdefault(DIRS_ENV, os.pathsep.join(real_dirs())).split(os.pathsep)
    for top in dirs:
        if top:
            _protected.extend({_norm(top), os.path.normcase(os.path.realpath(top))})
    sys.addaudithook(_hook)


def protected() -> list[str]:
    return list(_protected)


def snapshot() -> dict:
    """Size and modification time (never contents) of the real files a test must leave alone. This also sees a
    write by a process the hook is not in. The live Bridge's own log and database are left out: it writes them."""
    seen = {}
    for top in _protected:
        for name in ("config.yaml", "invites.json", "observer.token", "user.token", "tls/bridge-cert.pem",
                     "tls/bridge-key.pem"):
            try:
                info = os.stat(os.path.join(top, name))
            except OSError:
                continue
            seen[os.path.join(top, name)] = (info.st_size, info.st_mtime_ns)
    return seen


def take() -> str:
    """What was refused since the last call, one line each; the note is cleared."""
    mark = os.environ.get(MARK_ENV)
    if not mark or not os.path.exists(mark):
        return ""
    with open(mark, encoding="utf-8") as fh:
        noted = fh.read()
    os.unlink(mark)
    return noted
