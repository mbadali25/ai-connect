"""Cases for windows_needed.py, on throwaway repositories. Run by the CI checks job:

python -m unittest discover -s scripts/ci -p "test_*.py"
"""
import os
import subprocess
import tempfile
import unittest

from windows_needed import changed_files, needs_windows


class NeedsWindows(unittest.TestCase):
    def test_must_skip(self):
        for files in (["README.md"], ["docs/README.md", "docs/adr/0001.md"],
                      ["plugin/ai-connect/CHANGELOG.md", "TODO.md"]):
            self.assertFalse(needs_windows(files), files)

    def test_must_run(self):
        for files in (None, [], [".github/workflows/ci.yml"], ["README.md", "plugin/ai-connect/client/server.py"],
                      ["scripts/ci/windows_needed.py"], ["plugin/ai-connect/docs/x.txt"], ["docsite/a.py"],
                      ["a.mdx"], ["ruff.toml"], ["docs/setup/switch-marketplace.ps1"],
                      ["docs/setup/switch-marketplace.sh"], ["docs/a.png"]):
            self.assertTrue(needs_windows(files), files)


class ChangedFiles(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        self.git("init", "-q", "--object-format=sha256")
        self.git("checkout", "-q", "-b", "main")
        self.base = self.commit("code.py", "print('a long enough line to be seen as a rename')\n")

    def git(self, *args):
        config = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                  "-c", "core.hooksPath=" + os.devnull]
        return subprocess.run(["git", *config, *args], cwd=self.repo, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit(self, path, text):
        with open(os.path.join(self.repo, path), "w", encoding="utf-8") as fh:
            fh.write(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", path)
        return self.git("rev-parse", "HEAD")

    def test_push_lists_every_commit_since_before(self):
        self.commit("other.py", "x\n")
        self.commit("notes.md", "x\n")
        self.assertEqual(changed_files("push", self.base, self.repo), ["notes.md", "other.py"])

    def test_pull_request_lists_what_the_merge_adds_to_the_base(self):
        self.git("checkout", "-q", "-b", "topic")
        self.commit("notes.md", "x\n")
        self.git("checkout", "-q", "main")
        self.commit("base-moved.py", "x\n")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "topic")
        self.assertEqual(changed_files("pull_request", cwd=self.repo), ["notes.md"])

    def test_a_rename_to_documentation_lists_the_old_path(self):
        self.git("mv", "code.py", "code.md")
        self.git("commit", "-q", "-m", "rename")
        self.assertEqual(changed_files("push", self.base, self.repo), ["code.md", "code.py"])

    def test_unknown(self):
        self.commit("notes.md", "x\n")
        for event, before in (("workflow_dispatch", self.base), ("push", ""), ("push", "0" * 64),
                              ("push", "1" * 64), ("pull_request", "")):  # HEAD is not a merge
            self.assertIsNone(changed_files(event, before, self.repo), (event, before))


if __name__ == "__main__":
    unittest.main()
