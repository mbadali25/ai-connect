#!/usr/bin/env python3
"""Decide whether CI needs its Windows tests job.

Prints ``windows=false`` only when every changed file is Markdown (``*.md``), else
``windows=true``; ``docs/`` also holds scripts. Anything it cannot work out (manual run, first
push, missing history, git failure, empty diff) is ``windows=true``.

Reads ``GITHUB_EVENT_NAME`` and, for a push, ``BEFORE_SHA``. Standard library only.
"""
import os
import subprocess
import sys


def is_documentation(path):
    return path.endswith(".md")


def needs_windows(files):
    """``files`` is the list of changed paths, or None when it is unknown."""
    return not files or not all(is_documentation(f) for f in files)


def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def changed_files(event, before="", cwd="."):
    """The paths this run changes, or None when they cannot be determined."""
    try:
        if event == "pull_request":
            # HEAD is the merge of the PR into its base: the first parent is the base.
            # The second parent has to exist, or HEAD is not that merge.
            _git(cwd, "rev-parse", "--verify", "--quiet", "HEAD^2")
            base = "HEAD^1"
        elif event == "push" and before.strip("0"):  # all zeros: a new branch
            base = before
        else:
            return None
        # --no-renames: code renamed to a .md file must still list the old path.
        out = _git(cwd, "diff", "--name-only", "--no-renames", "-z", base, "HEAD", "--")
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"cannot list the changed files: {exc}", file=sys.stderr)
        return None
    return [os.fsdecode(p) for p in out.split(b"\0") if p]


def main():
    files = changed_files(os.environ.get("GITHUB_EVENT_NAME", ""), os.environ.get("BEFORE_SHA", ""))
    print(f"changed files: {'unknown' if files is None else len(files)}", file=sys.stderr)
    print(f"windows={'true' if needs_windows(files) else 'false'}")


if __name__ == "__main__":
    main()
