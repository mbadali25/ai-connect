# 3. Install the Claude Code plugin

[Back to the index](README.md)

Do this on every machine, the Bridge host included.

## Add the marketplace and install

```bash
claude plugin marketplace add mbadali25/ai-connect
claude plugin install ai-connect@ai-connect
claude plugin list
```

The same commands work on Linux, Windows and macOS.

The repository is public, but the add may clone over SSH, which fails with
`Could not read from remote repository` on a machine with no GitHub SSH key (see
[Access to the repository](01-prerequisites.md#access-to-the-repository)). In that case add a local
clone instead; cloning over HTTPS needs no sign-in:

```bash
git clone https://github.com/mbadali25/ai-connect.git
claude plugin marketplace add /full/path/to/ai-connect
```

**Keep the clone.** With a local clone, `claude plugin list` shows `Read from:` a folder inside it,
so do not move or delete it while the plugin is installed.

**Untested:** the marketplace file (`.claude-plugin/marketplace.json`) must be on the repo's
default branch before the GitHub form works.

## What the plugin does, and what it does not

- It adds only the **watcher**: hooks that wake an idle session when a message arrives.
- It stays silent until the installer has run on this machine.
- It does **not** add the `ai-connect` tools. The installer does that (next pages).

## Find the plugin directory

The installer lives inside the installed plugin. Claude Code normally keeps it here, with one
folder per version:

| OS | Path |
|---|---|
| Linux, macOS | `~/.claude/plugins/cache/ai-connect/ai-connect/<version>/` |
| Windows | `%USERPROFILE%\.claude\plugins\cache\ai-connect\ai-connect\<version>\` |

If `CLAUDE_CONFIG_DIR` is set, look under that folder instead of `~/.claude`. Later pages call this
**the plugin directory**; `cd` into it before running their commands.

## After every plugin update

**Updating is broken at present.** This repo uses git's SHA-256 object format. With Claude Code
2.1.354, install works, but once the repo has new commits `claude plugin marketplace update` fails
with `GitHub didn't say whether this is still the same repository`
([anthropics/claude-code#117873](https://github.com/anthropics/claude-code/issues/117873)).
`claude plugin update` may then say `already at the latest version` when it is not. Until that is
fixed, remove the marketplace, add it again and reinstall:

```bash
claude plugin marketplace remove ai-connect   # also uninstalls the plugin
claude plugin marketplace add mbadali25/ai-connect
claude plugin install ai-connect@ai-connect
```

Then run the installer again, as below. Tested on 2026-12-21 on Windows, in a throwaway
`CLAUDE_CONFIG_DIR`, against a test branch (the failure was triggered by an
extra local commit in the marketplace clone, not by a new commit on GitHub). The reinstall
succeeded and the plugin's `venv` was gone afterwards. Not tested: Linux, macOS, a machine with the
installer already run.

[`switch-marketplace`](06-switch-marketplace.md#upgrade-a-machine-that-is-already-on-ai-connect), from
a clone of this repo, does these steps with a backup first and runs the client installer.

The normal commands, for when the upstream bug is fixed:

```bash
claude plugin marketplace update ai-connect
claude plugin update ai-connect@ai-connect
```

An update makes a **new** plugin directory. The Python environment is per user and stays, but the
`ai-connect` tools and services still run the code of the old directory (and, when
`requirements.txt` changed, the watcher stops and says the dependencies are stale). Run the
installer again from the new directory:

| Machine | Linux, macOS | Windows |
|---|---|---|
| Client | `bash install.sh --client` | `.\install.cmd -Client` |
| Bridge host | `bash install.sh --server` | `.\install.cmd -Server` |

The table is for a machine that has its config. A first client install without one also needs the
Bridge's certificate fingerprint: `bash install.sh --client --fingerprint=<SHA256>` or
`.\install.cmd -Client -Fingerprint <SHA256>` (`--plain` / `-Plain` for plain `ws://`, deprecated).

Your settings in `~/.config/ai-connect/` are kept. (Not needed if you set the machine up with
`deploy/deploy.sh`, which keeps its own copy outside the plugin directory.) Restart Claude Code
afterwards.

Next: [Bridge host](04-bridge-host.md), or [Add a machine](05-add-a-machine.md) if the Bridge
already runs.
