"""deploy tailnet-setup: the once-per-tailnet admin work, through the Tailscale API.

  deploy tailnet-setup [--apply [--yes]] [--json] [--admin WHO] [--acl FILE] [--device NAME]
                       [--keep-plain | --close-plain] [--tailnet NAME] [--no-install-tailscale] [--accept-dns]

tcp:9999 (plain ws://) is in the policy when the tailnet grants it already, or,
with no Bridge grant yet, unless this machine's Bridge requires TLS; --keep-plain
adds it and --close-plain drops it. A file given with --acl is applied as written.

Five steps: Tailscale on this machine, the policy file validated, the tailnet
policy compared with it (and replaced only with --apply, after a backup), the
Bridge machine tagged tag:bridge, and the OAuth client that mint-key and revoke
use created and stored. Without --apply nothing is changed anywhere: it is the
preview. Every call is documented at https://tailscale.com/api.

The API access token is used for this run only and never stored or printed:
it comes from TS_API_TOKEN, then the OS credential store (keyring: service
ai-connect-tailscale, user api_token), then a prompt when there is a terminal.
With no terminal it never waits for an answer: --apply then needs --yes.
--json prints one JSON object on stdout (the steps, secrets redacted) and sends
the text for a person to stderr.
"""
from __future__ import annotations

import datetime
import difflib
import getpass
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import ts_install  # pylint: disable=import-error
from deploy_core import (CONFIG_DIR, EXIT_OK, EXIT_USAGE, PLUGIN, Failure, Run,  # pylint: disable=import-error
                         has_terminal, human_to_stderr, out, run, tsadmin)

API_DOCS = "https://tailscale.com/api"
OAUTH_CONSOLE = "https://login.tailscale.com/admin/settings/oauth"
ACL_TEMPLATE = PLUGIN / "vpn" / "acl-template.hujson"
ADMIN_PLACEHOLDER = "admin@example.com"
ADMIN_RE = re.compile(r"^(autogroup:[a-z-]+|group:[A-Za-z0-9_-]+|[^@\s\"\\]+@[^@\s\"\\]+)$")
TAILNET_RE = re.compile(r"^[A-Za-z0-9.@_-]+$")
BRIDGE_TAG = "tag:bridge"
# What mint-key (auth_keys) and revoke (devices:core) need, and nothing else
OAUTH_SCOPES = ["auth_keys", "devices:core"]
OAUTH_DESCRIPTION = "ai-connect mint-key and revoke"
BACKUP_DIR = CONFIG_DIR / "acl-backups"


# ---------------------------------------------------------------- API


def call(method: str, path: str, token: str, *, text: str | None = None, body: dict | None = None,
         accept: str = "application/json", if_match: str | None = None) -> tuple[int, dict, str]:
    """One Tailscale API call: (status, response headers, body text). text is sent as HuJSON, body as JSON."""
    headers = {"Accept": accept, "Authorization": f"Bearer {token}"}
    data = None
    if text is not None:
        data, headers["Content-Type"] = text.encode("utf-8"), "application/hujson"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode("utf-8"), "application/json"
    if if_match is not None:
        headers["If-Match"] = if_match
    url = f"{tsadmin.API_BASE}{path}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, dict(resp.headers.items()), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as err:
        return err.code, dict(err.headers.items()), err.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as err:
        raise Failure(f"could not reach {urllib.parse.urlsplit(url).netloc}: {getattr(err, 'reason', err)}") from None


def parsed(text: str) -> dict:
    try:
        value = json.loads(text) if text.strip() else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def refusal(what: str, status: int, text: str) -> Failure:
    payload = parsed(text)
    message = str(payload.get("message") or payload.get("error") or text.strip()[:200] or "no message")
    hint = " (is the API access token valid, and may it do this?)" if status in (401, 403) else ""
    return Failure(f"{what} failed: HTTP {status}: {message}{hint}")


def api_token() -> str:
    token = os.environ.get("TS_API_TOKEN", "").strip()
    if not token:
        try:
            import keyring  # pylint: disable=import-error,import-outside-toplevel  # optional
            token = (keyring.get_password(tsadmin.KEYRING_SERVICE, "api_token") or "").strip()
        except Exception:  # pylint: disable=broad-exception-caught  # no keyring: the other sources remain
            token = ""
    if not token and has_terminal():
        out("  A Tailscale API access token is needed once (admin console > Settings > Keys >")
        out("  Generate access token). It is used for this run and not stored.")
        token = getpass.getpass("  API access token: ").strip()
    if not token:
        raise Failure("no Tailscale API access token: set TS_API_TOKEN, store it with `keyring set "
                      f"{tsadmin.KEYRING_SERVICE} api_token`, or run this in a terminal to be asked", EXIT_USAGE)
    tsadmin.remember_secret(token)
    return token


# ---------------------------------------------------------------- policy


def wanted_policy(args) -> str:
    path = Path(args.acl) if args.acl else ACL_TEMPLATE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as err:
        raise Failure(f"cannot read the policy file {path}: {err.strerror}", EXIT_USAGE) from None
    return text.replace(ADMIN_PLACEHOLDER, args.admin).replace("\r\n", "\n")


# ---------------------------------------------------------------- tcp:9999


PLAIN_PORT = 9999
# What the template says for tcp:9999, and the text without it; its tests then deny the port
CLOSE_PLAIN = (('"tcp:9999", "tcp:10000"', '"tcp:10000"'),
               ('"accept": ["tag:bridge:9999", "tag:bridge:10000"]', '"accept": ["tag:bridge:10000"]'),
               ('["tag:bridge:22",', '["tag:bridge:9999", "tag:bridge:22",'))


def parse_policy(text: str) -> dict | None:
    """A HuJSON policy as a mapping (comments and trailing commas dropped), None when it cannot be read."""
    # Strings are matched first, so nothing inside one is taken for a comment or a comma
    string = r'"(?:\\.|[^"\\])*"'
    text = re.sub(rf"({string})|//[^\n]*|/\*.*?\*/", lambda m: m.group(1) or "", text, flags=re.DOTALL)
    text = re.sub(rf"({string})|,(?=\s*[}}\]])", lambda m: m.group(1) or "", text)
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def names_port(spec: str, port: int) -> bool:
    """Whether "22,9000-10000" names port; "*" does not: it is every port."""
    for part in spec.split(","):
        first, _, last = part.strip().partition("-")
        if first.isdigit() and (not last or last.isdigit()) and int(first) <= port <= int(last or first):
            return True
    return False


# Rule keys as this code reads them. Tailscale also takes other capitalisations and the old users/ports
RULE_KEYS = ("action", "src", "dst", "ip", "proto")
LEGACY_KEYS = ("users", "ports")


def policy_rules(policy: dict) -> list[tuple[list[str], list[str], list[str]]]:
    """(sources, destination hosts, TCP port specs) of every grant and accept rule. ValueError for a key in
    another capitalisation or a legacy one: the rule would be read as empty."""
    if any(key != key.lower() and key.lower() in ("acls", "grants") for key in policy):
        raise ValueError("a rules block in another capitalisation")
    grants, acls = policy.get("grants") or [], policy.get("acls") or []
    for rule in [*grants, *acls]:
        for key in rule.keys():
            if key.lower() in LEGACY_KEYS or (key != key.lower() and key.lower() in RULE_KEYS):
                raise ValueError(f"a rule with the key {key!r}")
    rules = []
    for grant in grants:
        specs = []
        for item in grant.get("ip") or []:
            proto, sep, ports = str(item).rpartition(":")
            if not sep or proto in ("tcp", "*"):
                specs.append(ports)
        rules.append((list(grant.get("src") or []), [str(d) for d in grant.get("dst") or []], specs))
    for acl in acls:
        if str(acl.get("proto") or "tcp") not in ("tcp", "6"):
            continue
        for destination in acl.get("dst") or []:
            host, _, ports = str(destination).rpartition(":")
            rules.append((list(acl.get("src") or []), [host], [ports]))
    return rules


def grants_plain(host: str, sources: list[str], specs: list[str], bridge: bool) -> bool:
    """Whether one rule's destination grants tcp:9999 on what may be the Bridge. bridge: some rule names
    tag:bridge, wherever it stands in the policy."""
    peers = bool({"*", "autogroup:tagged", tsadmin.DEFAULT_TAG} & set(sources))
    exact = any(str(PLAIN_PORT) in (part.strip() for part in spec.split(",")) for spec in specs)
    covered = any(names_port(spec, PLAIN_PORT) for spec in specs)
    if host == BRIDGE_TAG:
        # "*" is every port: the admin's own such rule is not the peers'
        return covered or ("*" in specs and peers)
    # Every port from the peers, where some rule names the Bridge (without one: a tailnet not set up yet)
    every = peers and bridge and "*" in specs
    if host in ("*", "autogroup:tagged"):
        # Both take in the Bridge. A tailnet's untouched allow-all rule is not a Bridge grant (ADR 0012)
        return exact or (peers and covered) or every
    # Another tag or a group is another machine
    if host.startswith(("tag:", "group:", "autogroup:")):
        return False
    # An address or alias may be the Bridge: 9999 itself counts from anyone, a range or "*" from the peers only.
    # A range needs no tag:bridge rule (it may grant the Bridge by address, and apply replaces the policy); "*" does
    return exact or (peers and covered) or every


def plain_granted(current: str) -> bool | None:
    """Whether the tailnet's policy grants the Bridge tcp:9999. None: it holds no Bridge grant yet. A policy
    that cannot be read counts as granting it."""
    policy = parse_policy(current)
    try:
        rules = policy_rules(policy) if policy is not None else None
    except (AttributeError, TypeError, ValueError):
        rules = None
    if rules is None:
        return True
    bridge = any(BRIDGE_TAG in hosts for _sources, hosts, _specs in rules)
    if any(grants_plain(host, sources, specs, bridge) for sources, hosts, specs in rules for host in hosts):
        return True
    return False if bridge else None


def without_plain(policy: str) -> str:
    for old, new in CLOSE_PLAIN:
        if policy.count(old) != 1:
            raise Failure(f"the policy template no longer holds {old!r} once, so tcp:{PLAIN_PORT} cannot be taken "
                          "out of it; nothing was applied")
        policy = policy.replace(old, new)
    return policy


def choose_policy(args, current: str, policy: str) -> str:
    """The policy to apply: the file, with tcp:9999 kept or taken out (ADR 0012). --acl is applied as written."""
    if args.acl:
        return policy
    if args.keep_plain or args.close_plain:
        keep, why = args.keep_plain, "--keep-plain" if args.keep_plain else "--close-plain"
    else:
        granted = plain_granted(current)
        if granted is None:
            # a peer set up before 0.2.59, or with --plain, is on ws://: only a Bridge known to refuse it goes without
            keep = bool(args.device) or not args.requires_tls()
            why = "no Bridge grant yet, and " + (
                "the Bridge is not known to require TLS" if keep else "this machine's Bridge requires TLS")
        else:
            keep, why = granted, "the tailnet grants it now" if granted else "the tailnet does not grant it now"
    out(f"  tcp:{PLAIN_PORT} (plain ws://): {'kept' if keep else 'not granted'} ({why})")
    if not keep:
        out("  A Bridge or peer still on ws:// cannot be reached through this policy: pass --keep-plain for those. "
            "Peers set up before 0.2.59, or with --plain, are on ws://.")
    return policy if keep else without_plain(policy)


def read_policy(token: str, tailnet: str) -> tuple[dict, str]:
    status, headers, current = call("GET", f"/tailnet/{tailnet}/acl", token, accept="application/hujson")
    if status != 200:
        raise refusal("reading the tailnet policy", status, current)
    return headers, current.replace("\r\n", "\n")


def step_validate(r: Run, token: str, tailnet: str, policy: str) -> None:
    r.step("Policy file")
    status, _headers, text = call("POST", f"/tailnet/{tailnet}/acl/validate", token, text=policy)
    # 200 with an empty body is a pass; a body with a message is a policy the tailnet would refuse
    message = parsed(text).get("message")
    if status == 200 and not message and text.strip() not in ("", "{}", "null"):
        raise Failure("Tailscale answered the policy validation with something that is neither a pass nor a "
                      "refusal; nothing was applied")
    if status != 200 or message:
        details = "; ".join(str(item.get("errors") or item) for item in parsed(text).get("data") or []
                            if isinstance(item, dict))
        if status == 200:
            raise Failure(f"Tailscale refuses the policy file: {message}{': ' + details if details else ''}")
        raise refusal("policy validation", status, text)
    out("  done: Tailscale validated the policy file and its tests")


def step_policy(r: Run, token: str, tailnet: str, policy: str, confirmed: bool,
                held: tuple[dict, str]) -> None:
    """held: read_policy's answer, the one the policy was chosen by; its ETag guards the write."""
    r.step("Tailnet policy")
    headers, current = held
    if current.strip() == policy.strip():
        r.already("the tailnet policy is this policy file")
        return
    etag = next((value for key, value in headers.items() if key.lower() == "etag"), None)
    if not etag:
        # Without it the write could not tell that someone else changed the policy meanwhile
        raise Failure("Tailscale sent no ETag with the current policy, so a change by someone else could not be "
                      "detected; nothing was applied")
    out("  the tailnet policy differs from the policy file (- now, + after):")
    for line in difflib.unified_diff(current.splitlines(), policy.splitlines(), "tailnet policy", "policy file",
                                     lineterm="", n=2):
        out(f"    {line}")
    out("  applying REPLACES the whole tailnet policy with the policy file.")

    def apply() -> None:
        if not confirmed and input("  Replace the whole tailnet policy with the policy file? [y/N] ").strip().lower() \
                not in ("y", "yes"):
            raise Failure("not confirmed; the tailnet policy was left as it is")
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = BACKUP_DIR / f"policy-{stamp}.hujson"
        tsadmin.private_dir(BACKUP_DIR.parent)
        tsadmin.write_owner_only(backup, current)
        r.record("backup", str(backup))
        out(f"  backup of the policy as it was: {backup}")
        status, _headers, text = call("POST", f"/tailnet/{tailnet}/acl", token, text=policy, if_match=etag)
        if status == 412:
            raise Failure("the tailnet policy changed while this ran (HTTP 412); nothing was applied, run it again")
        if status != 200:
            raise refusal("applying the policy", status, text)
    r.change("replace the tailnet policy with the policy file", apply)


# ---------------------------------------------------------------- bridge tag


def find_device(args, token: str, tailnet: str, joined: bool) -> tuple[str, str]:
    """(device id, what to call it) for --device, or for this machine."""
    if args.device:
        status, _headers, text = call("GET", f"/tailnet/{tailnet}/devices", token)
        if status != 200:
            raise refusal("device list", status, text)
        want = args.device.lower()
        matches = [d for d in parsed(text).get("devices") or []
                   if want in {str(d.get("hostname", "")).lower(), str(d.get("name", "")).lower(),
                               str(d.get("name", "")).split(".", maxsplit=1)[0].lower()}]
        if len(matches) != 1:
            raise Failure(f"{len(matches)} devices are named '{args.device}'; --device must name exactly one")
        return str(matches[0].get("nodeId") or matches[0].get("id")), f"device '{args.device}'"
    if not joined:
        return "", "this machine"
    res = run([tsadmin.tailscale_bin(), "status", "--json"], timeout=30)
    try:
        node_id = str((json.loads(res.stdout or "{}").get("Self") or {}).get("ID") or "")
    except ValueError:
        node_id = ""
    if not node_id:
        raise Failure("could not read this machine's node ID from `tailscale status --json`; "
                      "pass --device NAME to tag the Bridge machine by name")
    return node_id, "this machine"


def step_tag(r: Run, args, token: str, tailnet: str, joined: bool) -> None:
    r.step(f"Bridge machine tagged {BRIDGE_TAG}")
    device, label = find_device(args, token, tailnet, joined)
    if not device:
        out(f"  would: tag this machine {BRIDGE_TAG} once it is on the tailnet")
        return
    path = f"/device/{urllib.parse.quote(device, safe='')}"
    status, _headers, text = call("GET", path, token)
    if status != 200:
        raise refusal(f"reading {label} from the tailnet", status, text)
    tags = [str(tag) for tag in parsed(text).get("tags") or []]
    if BRIDGE_TAG in tags:
        r.already(f"{label} ({device}) is tagged {BRIDGE_TAG}")
    else:
        def tag() -> None:
            status, _headers, text = call("POST", f"{path}/tags", token, body={"tags": [*tags, BRIDGE_TAG]})
            if status != 200:
                raise refusal(f"tagging {label}", status, text)
        r.change(f"tag {label} ({device}) {BRIDGE_TAG}", tag)
    # Joined by a login, the node keeps an expiring key once tagged: the Bridge would drop off the tailnet
    if parsed(text).get("keyExpiryDisabled"):
        r.already(f"{label}'s node key expiry is off")
        return

    def no_expiry() -> None:
        status, _headers, text = call("POST", f"{path}/key", token, body={"keyExpiryDisabled": True})
        if status != 200:
            raise refusal(f"turning key expiry off for {label}", status, text)
    r.change(f"turn key expiry off for {label} ({device})", no_expiry)


# ---------------------------------------------------------------- OAuth client


def store_oauth(cid: str, secret: str) -> str:
    """Keep the OAuth client where mint-key finds it. Returns where it went."""
    try:
        import keyring  # pylint: disable=import-error,import-outside-toplevel  # optional; the OS credential store
        keyring.set_password(tsadmin.KEYRING_SERVICE, "oauth_client_id", cid)
        keyring.set_password(tsadmin.KEYRING_SERVICE, "oauth_client_secret", secret)
        if keyring.get_password(tsadmin.KEYRING_SERVICE, "oauth_client_secret") != secret:
            raise RuntimeError("the credential store did not return what was stored")
        tsadmin.oauth_file().unlink(missing_ok=True)
        return "the OS credential store"
    except Exception as err:  # pylint: disable=broad-exception-caught  # no keyring, or no backend: the file takes it
        # Half a pair left in the store would be read before the file, and be wrong
        for field in ("oauth_client_id", "oauth_client_secret"):
            try:
                import keyring  # pylint: disable=import-error,import-outside-toplevel
                keyring.delete_password(tsadmin.KEYRING_SERVICE, field)
            except Exception:  # pylint: disable=broad-exception-caught  # nothing there, or no store
                pass
        why = ("Python keyring is not installed" if isinstance(err, ImportError)
               else f"keyring failed: {type(err).__name__}")
    target = tsadmin.oauth_file()
    if target.parent == CONFIG_DIR:  # an AI_CONNECT_OAUTH_FILE elsewhere is in a directory of the user's own
        tsadmin.private_dir(CONFIG_DIR)
    tsadmin.write_owner_only(target, json.dumps({"oauth_client_id": cid, "oauth_client_secret": secret}) + "\n")
    return (f"the owner-only file {target} ({why}; `pip install keyring` and run this again to move it "
            "into the OS credential store)")


def keyring_usable() -> bool:
    try:
        import keyring  # pylint: disable=import-error,import-outside-toplevel
        keyring.get_password(tsadmin.KEYRING_SERVICE, "oauth_client_id")
        return True
    except Exception:  # pylint: disable=broad-exception-caught  # absent, or no backend on this machine
        return False


def oauth_works(cid: str, secret: str) -> tuple[bool, int]:
    status, payload = tsadmin.http("POST", f"{tsadmin.API_BASE}/oauth/token", form={
        "client_id": cid, "client_secret": secret, "grant_type": "client_credentials"})
    tsadmin.remember_secret(payload.get("access_token"))
    return status == 200 and bool(payload.get("access_token")), status


def console_steps(why: str) -> list[str]:
    return [f"  the API did not create the OAuth client ({why}). Create it by hand:",
            f"    1. open {OAUTH_CONSOLE} and choose Generate OAuth client",
            "    2. scopes: Keys > Auth Keys (write) and Devices > Core (write), both with tag:ai-peer",
            "    3. copy the client ID and the secret (shown once)"]


def ask_for_client() -> tuple[str, str]:
    cid = os.environ.get("TS_OAUTH_CLIENT_ID", "").strip()
    secret = os.environ.get("TS_OAUTH_CLIENT_SECRET", "").strip()
    if not (cid and secret) and has_terminal():
        cid = input("  OAuth client ID: ").strip()
        secret = getpass.getpass("  OAuth client secret: ").strip()
    if not (cid and secret):
        raise Failure("the OAuth client is not set up yet: create it as described above, then run this again "
                      "with TS_OAUTH_CLIENT_ID and TS_OAUTH_CLIENT_SECRET set (or in a terminal, to be asked)")
    tsadmin.remember_secret(secret)
    return cid, secret


def store_is_readable() -> None:
    """Stop when it cannot be told whether a client is already stored: a second one must not be created."""
    try:
        import keyring  # pylint: disable=import-error,import-outside-toplevel
        held = [bool(keyring.get_password(tsadmin.KEYRING_SERVICE, field))
                for field in ("oauth_client_id", "oauth_client_secret")]
        if any(held) and not all(held):
            raise Failure("the OS credential store holds only half of an OAuth client (its ID or its secret), so "
                          f"it cannot be used; delete that entry (keyring del {tsadmin.KEYRING_SERVICE} "
                          f"oauth_client_id / oauth_client_secret), revoke the client at {OAUTH_CONSOLE}, and run "
                          "this again")
    except ImportError:
        pass
    except Failure:
        raise
    except Exception as err:  # pylint: disable=broad-exception-caught
        # No backend at all (a headless machine) is an answer: nothing is stored there. Anything else is not.
        if type(err).__name__ != "NoKeyringError":
            raise Failure(f"the OS credential store could not be read ({type(err).__name__}), so it cannot be "
                          "told whether an OAuth client is already stored; unlock it and run this again") from None
    path = tsadmin.oauth_file()
    if path.exists():
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            usable = isinstance(saved, dict) and saved.get("oauth_client_id") and saved.get("oauth_client_secret")
        except (OSError, ValueError):
            usable = False
        if not usable:
            raise Failure(f"{path} exists but holds no OAuth client that can be read; repair or delete it "
                          f"(and revoke its client at {OAUTH_CONSOLE}), then run this again")


def check_client(cid: str, secret: str, source: str | None) -> None:
    works, status = oauth_works(cid, secret)
    if not works:
        raise Failure(f"the stored OAuth client {cid} ({source}) was refused (HTTP {status}); delete it "
                      f"there, revoke it at {OAUTH_CONSOLE}, and run this again to create a new one")


def check_before_writing(args, token: str, tailnet: str) -> None:
    """What the tag and OAuth steps would refuse, asked before the policy (or anything else) is written."""
    if args.device:
        find_device(args, token, tailnet, True)
    if args.apply:  # a preview writes nothing and issues no token: it goes on to show the policy diff
        store_is_readable()
        cid, secret, source = tsadmin.stored_oauth_credentials(use_env=False)
        if cid:
            check_client(cid, secret, source)


def step_oauth(r: Run, token: str, tailnet: str) -> None:
    r.step("OAuth client for mint-key and revoke")
    store_is_readable()
    cid, secret, source = tsadmin.stored_oauth_credentials(use_env=False)
    if cid and r.dry_run:
        # The check is a token exchange, and a preview issues nothing
        out(f"  OAuth client {cid} is stored in the {source}; a preview does not check it against Tailscale")
        return
    if cid:
        check_client(cid, secret, source)
        if source and source.startswith("file") and keyring_usable():
            # A rerun after `pip install keyring` moves it out of the file
            r.change(f"move OAuth client {cid} from the owner-only file into the OS credential store",
                     lambda: store_oauth(cid, secret))
            return
        r.already(f"OAuth client {cid} is in the {source} and Tailscale accepts it")
        return

    def create() -> None:
        status, _headers, text = call("POST", f"/tailnet/{tailnet}/keys", token, body={
            "keyType": "client", "scopes": OAUTH_SCOPES, "tags": [tsadmin.DEFAULT_TAG],
            "description": OAUTH_DESCRIPTION})
        payload = parsed(text)
        new_id, new_secret = str(payload.get("id") or ""), str(payload.get("key") or "")
        tsadmin.remember_secret(new_secret)
        if status != 200 or not (new_id and new_secret):
            why = f"HTTP {status}: {payload.get('message') or 'no client in the answer'}"
            for line in console_steps(why):
                out(line)
            new_id, new_secret = ask_for_client()
            works, exchange = oauth_works(new_id, new_secret)
            if not works:
                raise Failure(f"Tailscale refused OAuth client {new_id} (HTTP {exchange}); nothing was stored")
            out(f"  OAuth client {new_id} stored in {store_oauth(new_id, new_secret)}")
            return
        try:
            where = store_oauth(new_id, new_secret)
        except Exception as err:  # pylint: disable=broad-exception-caught
            # Its secret is shown once and is now lost: a client nobody can use must not stay behind
            gone, _headers, _text = call("DELETE", f"/tailnet/{tailnet}/keys/{urllib.parse.quote(new_id, safe='')}",
                                         token)
            after = ("it was deleted again" if gone in (200, 204)
                     else f"deleting it failed (HTTP {gone}): revoke {new_id} at {OAUTH_CONSOLE}")
            raise Failure(f"OAuth client {new_id} was created but could not be stored ({type(err).__name__}); "
                          f"{after}") from None
        out(f"  OAuth client {new_id} stored in {where}")
    r.change(f"create an OAuth client ({', '.join(OAUTH_SCOPES)}; {tsadmin.DEFAULT_TAG}) and store it", create)


# ---------------------------------------------------------------- command


def cmd_tailnet_setup(args) -> int:
    if not ADMIN_RE.match(args.admin):
        raise Failure(f"--admin '{args.admin}' is not an email address, group:name or autogroup:name", EXIT_USAGE)
    if not TAILNET_RE.match(args.tailnet):
        raise Failure(f"--tailnet '{args.tailnet}' is not a tailnet name", EXIT_USAGE)
    if args.yes and not args.apply:
        raise Failure("--yes confirms --apply; without --apply there is nothing to confirm", EXIT_USAGE)
    if args.apply and not args.yes and not has_terminal():
        # Nobody is there to ask, and replacing a tailnet's policy is not something to do unasked
        raise Failure("--apply replaces the whole tailnet policy and there is no terminal to confirm it on: "
                      "pass --yes", EXIT_USAGE)
    if args.keep_plain and args.close_plain:
        raise Failure("--keep-plain and --close-plain contradict each other", EXIT_USAGE)
    if args.acl and (args.keep_plain or args.close_plain):
        raise Failure("--acl FILE is applied as written: take --keep-plain / --close-plain off, or edit the file",
                      EXIT_USAGE)
    policy = wanted_policy(args)
    tailnet = urllib.parse.quote(args.tailnet, safe="")
    r = Run(dry_run=not args.apply, total=5)
    if args.json:
        human_to_stderr()
    try:
        return run_steps(args, r, policy, tailnet)
    except (Failure, tsadmin.Failure) as err:
        if args.json:
            print(json.dumps({"command": "tailnet-setup", "ok": False, "applied": False,
                              "error": tsadmin.redact(str(err)), "steps": r.log}), flush=True)
        raise


def run_steps(args, r: Run, policy: str, tailnet: str) -> int:
    mode = "" if args.apply else " (preview: nothing changes without --apply)"
    out(f"=== AI-Connect deploy: tailnet-setup{mode} ===")
    token = api_token()
    check_before_writing(args, token, tailnet)
    r.step("Tailscale on this machine")
    joined = bool(args.device)
    if not args.device:
        joined = ts_install.step_tailscale(r, not args.no_install_tailscale, args.accept_dns)
    else:
        out(f"  not needed here: --device {args.device} names the Bridge machine")
    if not args.device:
        find_device(args, token, tailnet, joined)  # an unreadable node ID, before the policy is replaced
    held = read_policy(token, tailnet)
    policy = choose_policy(args, held[1], policy)
    step_validate(r, token, tailnet, policy)
    step_policy(r, token, tailnet, policy, args.yes, held)
    step_tag(r, args, token, tailnet, joined)
    step_oauth(r, token, tailnet)
    out("")
    if args.apply:
        out("The tailnet is set up. Next on this machine: deploy bridge --peer <name>")
    else:
        out("Preview only. Run it again with --apply to make these changes.")
    if args.json:
        cid, _secret, source = tsadmin.stored_oauth_credentials(use_env=False)
        print(json.dumps({"command": "tailnet-setup", "ok": True, "applied": bool(args.apply), "steps": r.log,
                          "oauth_client_id": cid or None, "oauth_client_stored_in": source}), flush=True)
    return EXIT_OK


def add_parser(sub, requires_tls) -> None:
    """requires_tls: whether this machine's Bridge config refuses ws:// (deploy reads the config)."""
    t = sub.add_parser("tailnet-setup", help="ADMIN, once per tailnet: policy, Bridge tag and OAuth client")
    t.add_argument("--apply", action="store_true", help="make the changes (without it: a preview)")
    t.add_argument("--yes", action="store_true",
                   help="with --apply: do not ask before the tailnet policy is replaced (needed without a terminal)")
    t.add_argument("--json", action="store_true",
                   help="print one JSON object on stdout (steps, secrets redacted); the text goes to stderr")
    t.add_argument("--admin", default="autogroup:admin",
                   help=f"who owns the tags and keeps access to the Bridge; replaces {ADMIN_PLACEHOLDER} in the "
                        "policy file (default: autogroup:admin)")
    t.add_argument("--acl", help="policy file to apply (default: vpn/acl-template.hujson)")
    t.add_argument("--keep-plain", action="store_true", help="grant the Bridge tcp:9999 (plain ws://)")
    t.add_argument("--close-plain", action="store_true",
                   help="drop tcp:9999: once every Bridge in the tailnet is on wss:// only")
    t.add_argument("--device", help="the Bridge machine's tailnet name, when it is not this machine")
    t.add_argument("--tailnet", default="-", help="tailnet to configure (default: the API token's own)")
    t.add_argument("--no-install-tailscale", action="store_true", help="fail instead of installing Tailscale")
    t.add_argument("--accept-dns", action="store_true", help="let Tailscale manage this machine's DNS (off by default)")
    t.set_defaults(func=cmd_tailnet_setup, requires_tls=requires_tls)
