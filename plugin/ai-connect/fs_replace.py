"""os.replace that waits out a Windows sharing violation.

Windows refuses to replace a file another handle has open without delete
sharing, which is how Python's own open() opens it: the Bridge polling
config.yaml, a virus scanner or an editor makes os.replace raise
PermissionError for as long as it holds the file. Those holds are short, so
the replace is tried again, for a bounded time. Every temp file + os.replace
write of config or state goes through here.

Standard library only: state_hooks.py and vpn/tsadmin.py run without the venv.
"""

from __future__ import annotations

import os
import time

TIMEOUT_SECONDS = 2.0
FIRST_DELAY_SECONDS = 0.001
MAX_DELAY_SECONDS = 0.05
# ERROR_ACCESS_DENIED, ERROR_SHARING_VIOLATION, ERROR_LOCK_VIOLATION
SHARING_WINERRORS = (5, 32, 33)


def replace(source: str | os.PathLike, target: str | os.PathLike, timeout: float = TIMEOUT_SECONDS) -> None:
    """os.replace(source, target); on Windows a sharing violation is retried until timeout seconds have passed.

    Atomic as os.replace is: every attempt either replaces the whole file or
    changes nothing. Any other error, and every error elsewhere than Windows,
    is raised at once. A lasting denial (an ACL, a read-only target) reads the
    same as a sharing violation, so it is raised after the timeout.
    """
    deadline = time.monotonic() + timeout
    delay = FIRST_DELAY_SECONDS
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError as err:
            if getattr(err, "winerror", None) not in SHARING_WINERRORS or time.monotonic() >= deadline:
                raise
        time.sleep(delay)
        delay = min(delay * 2, MAX_DELAY_SECONDS)
