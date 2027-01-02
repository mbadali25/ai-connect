"""A message that stdout's code page cannot write does not crash the command (CLDDEV-326).

A piped stdout on Windows is cp1252: a path with a character outside it (a user name in Polish or Cyrillic)
raised UnicodeEncodeError, in bridge-move after the backup's files were already written.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"


def printed(message: str, encoding: str) -> subprocess.CompletedProcess:
    code = (f"import sys; sys.path.insert(0, {str(DEPLOY)!r}); import deploy_core; "
            f"deploy_core.out({ascii(message)})")
    return subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, check=False, timeout=60,
                          env=dict(os.environ, PYTHONIOENCODING=encoding, PYTHONUTF8="0"))


@pytest.mark.parametrize("message, shown", [
    ("WARNING: fix C:/Users/\u0142ukasz/config.yaml", b"WARNING: fix C:/Users/\\u0142ukasz/config.yaml"),
    ("\u0414\u043c\u0438 done", b"\\u0414\\u043c\\u0438 done"),
], ids=["polish", "cyrillic"])
def test_what_the_code_page_cannot_write_is_escaped(message, shown):
    res = printed(message, "cp1252")
    assert res.returncode == 0, res.stderr
    assert res.stdout.rstrip() == shown


@pytest.mark.parametrize("encoding, expected", [("cp1252", "caf\u00e9"), ("utf-8", "\u0142 caf\u00e9")])
def test_what_it_can_write_is_left_as_it_is(encoding, expected):
    res = printed(expected, encoding)
    assert res.returncode == 0, res.stderr
    assert res.stdout.decode(encoding).rstrip() == expected
