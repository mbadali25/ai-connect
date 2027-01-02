"""Roles of the Bridge: which token may send which message types, and as whom.

A connection gets its identity from the token it shows in the handshake. The
Bridge knows every token only by its SHA-256, so the config does not give
any away:

- auth.peers maps each peer name (one per machine) to the hash of that
  machine's own token; the token may register (and watch) that name and its
  sessions, "<name>:<label>", and nothing else.
- auth.token, the legacy token all peers shared, counts only with
  auth.allow_shared_token: true. It may register any name that has no token
  of its own, so names are not bound to it; the Bridge warns when it is used.
- The observer token (observer_token_sha256) reads all traffic; the user
  token (user_token_sha256) lets a person write to agents as User:<name>.
"""

import hashlib
import hmac
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from config_loader import auth_entries

from .user_send import BRIDGE_SENDER, USER_PREFIX, is_reserved_name, is_user_name

# Every "User:<name>" is a session of this root: one user token, one sender
_USER_ROOT = USER_PREFIX.rstrip(":")

PEER = "peer"
OBSERVER = "observer"
USER = "user"

SHARED_CREDENTIAL = "shared"


@dataclass(frozen=True)
class SenderGroup:
    """The sender names one token answers for, as the store's and queue's limits count them.

    A root stands for itself and every "<root>:<label>". roots is None for
    every name (the shared token, whose holders cannot be told apart);
    excluded roots are someone else's.
    """
    roots: tuple[str, ...] | None
    excluded: tuple[str, ...] = ()

# The single truth on what each role may do; anything else is refused
ALLOWED_MESSAGE_TYPES: dict[str, frozenset[str]] = {
    PEER: frozenset({
        "register", "ping", "watch", "list_peers", "message",
        "set_state", "set_status", "notify_when_idle", "history",
    }),
    # Reads only: no register, so an observer can neither send nor hold a name
    OBSERVER: frozenset({"observe", "history_all", "list_peers", "ping"}),
    # Sends only; replies and everything else are read with the observer token
    USER: frozenset({"user_send", "ping"}),
}

# What may follow "<name>:" in a session's name. No colon, so a label cannot
# reach into a name enrolled below this one
SESSION_LABEL = re.compile(r"[A-Za-z0-9._-]{1,64}")
# For names no label rule bounds (the shared token's, a name only asked about)
MAX_NAME_LENGTH = 256


def token_sha256(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Identity:
    """Who a connection is: its role and, for a per-peer token, its one name."""
    role: str
    peer_name: str | None = None
    shared: bool = False

    @property
    def credential(self) -> str:
        """Which token this is, without the token: decides who may reclaim a name."""
        if self.shared:
            return SHARED_CREDENTIAL
        return f"{self.role}:{self.peer_name or ''}"


def _bearer_token(authorization: str) -> str | None:
    scheme, _, token = authorization.partition(" ")
    if scheme != "Bearer" or not token:
        return None
    return token


class Roles:
    """Maps the token of a handshake to its identity."""

    def __init__(
        self,
        peer_token_sha256: dict[str, str],
        observer_token_sha256: str = "",
        user_token_sha256: str = "",
        shared_token: str | None = None,
        allow_shared_token: bool = False,
        allow: Mapping[str, Iterable[str]] | None = None,
    ):
        # The rules (reserved names, hex, no token twice) are config_loader's, shared with every writer
        entries = [
            (digest, Identity(PEER, shared=True) if role == "shared" else Identity(role, name))
            for digest, role, name in auth_entries(
                peer_token_sha256, observer_token_sha256, user_token_sha256, shared_token, allow_shared_token
            )
        ]
        self._shared_sha256 = token_sha256(shared_token) if shared_token else None
        self._entries = entries
        self._bound_names = frozenset(peer_token_sha256)
        self._allow = {name: frozenset(entries) for name, entries in (allow or {}).items()}
        self._peer_digests = {name: digest.lower() for name, digest in peer_token_sha256.items()}

    def identity_for(self, authorization: str) -> Identity | None:
        """The identity of an "Authorization: Bearer <token>" header, None if unknown."""
        token = _bearer_token(authorization)
        if token is None:
            return None
        return self.identity_for_digest(token_sha256(token))

    def identity_for_digest(self, sent: str) -> Identity | None:
        """The identity of a token known by its SHA-256, None if unknown.

        What the auth reload asks of each live connection: a connection whose
        token's digest no longer maps to the same identity is closed.
        """
        found = None
        # Compare against every entry, so the time taken does not tell which matched
        for known, identity in self._entries:
            if hmac.compare_digest(sent, known):
                found = identity
        return found

    def credentials(self) -> dict[str, str]:
        """Identity.credential -> token digest of every token that is let in."""
        return {identity.credential: digest for digest, identity in self._entries}

    def refusal_reason(self, authorization: str) -> str:
        """Why identity_for refused this header, for the log; never the token."""
        token = _bearer_token(authorization)
        if token is None:
            return "missing_token"
        if self._shared_sha256 and hmac.compare_digest(token_sha256(token), self._shared_sha256):
            return "shared_token_disabled"
        return "unknown_token"

    def owner(self, name: str) -> str | None:
        """The enrolled name that name is, or is a session of ("<owner>:..."), None if nobody's.

        Compared with the separator, so "Mini" does not own "MiniOther:x". When
        auth.peers holds both "Host" and "Host:Alice", the longer one owns what
        is under it.
        """
        owners = [bound for bound in self._bound_names if name == bound or name.startswith(bound + ":")]
        return max(owners, key=len, default=None)

    def restriction_of(self, name: str) -> str | None:
        """The auth.allow key that restricts name, None if it is unrestricted.

        An enrolled machine's restriction covers its sessions. A name no machine owns (shared token) is
        restricted by the key it is or sits under.
        """
        owner = self.owner(name)
        if owner is not None:
            return owner if owner in self._allow else None
        under = [key for key in self._allow if name == key or name.startswith(key + ":")]
        return max(under, key=len, default=None)

    def permits(self, me: str, other: str) -> bool:
        """Whether me's own restriction lets it deal with other; always True for an unrestricted me.

        A restricted peer deals with its own machine's sessions, the Bridge's notices and what its list
        names: a session by its full name, a machine by name (every session of it), "User:<name>". A name
        no enrolled machine owns never matches an entry, so a shared-token holder cannot take a listed one.
        """
        restriction = self.restriction_of(me)
        if restriction is None or other == BRIDGE_SENDER:
            return True
        allowed = self._allow[restriction]
        if is_user_name(other):
            return other in allowed
        owner = self.owner(other)
        return owner is not None and (owner == restriction or other in allowed or owner in allowed)

    def can_talk(self, first: str, second: str) -> bool:
        """Whether anything of one may reach the other: each side's restriction has to permit it."""
        return self.permits(first, second) and self.permits(second, first)

    def restricted_peers(self) -> dict[str, str]:
        """Enrolled and restricted: name -> token digest."""
        return {name: digest for name, digest in self._peer_digests.items() if name in self._allow}

    def unenrolled_restrictions(self) -> int:
        """How many auth.allow keys name no enrolled peer (a typo, or a peer not yet joined)."""
        return len(self._allow.keys() - self._bound_names)

    def sender_group(self, name: str) -> SenderGroup:
        """Everything that counts against the same limits as the sender name."""
        if is_user_name(name):
            return SenderGroup((_USER_ROOT,))
        if name == BRIDGE_SENDER:
            return SenderGroup((BRIDGE_SENDER,))
        owner = self.owner(name)
        if owner is None:
            return SenderGroup(None, tuple(sorted(self._bound_names)) + (_USER_ROOT, BRIDGE_SENDER))
        below = tuple(sorted(bound for bound in self._bound_names if bound.startswith(owner + ":")))
        return SenderGroup((owner,), below)

    def is_machine(self, name: str) -> bool:
        """Whether name is enrolled in auth.peers: a message to it reaches every session under it."""
        return name in self._bound_names

    def register_refusal(self, identity: Identity, name: str) -> str | None:
        """Why identity may not register name, None if it may.

        A per-peer token registers its own name and its sessions,
        "<name>:<label>": several Claude Code sessions on one machine, each
        reachable, with the one token the machine was enrolled with.
        """
        if is_reserved_name(name):
            return "reserved_name"
        if identity.peer_name is not None:
            if self.owner(name) != identity.peer_name:
                return "name_not_bound_to_token"
            if name != identity.peer_name and not SESSION_LABEL.fullmatch(name[len(identity.peer_name) + 1:]):
                return "invalid_session_label"
        if identity.shared and self.owner(name) is not None:
            return "name_bound_to_other_token"
        if identity.shared and len(name) > MAX_NAME_LENGTH:
            return "invalid_session_label"
        return None

    def watch_refusal(self, identity: Identity, name: str) -> str | None:
        """Why identity may not watch name (read the messages to it), None if it may.

        A per-peer token watches only its own name and its sessions. The
        shared token cannot be told apart from any other peer, so it keeps
        the old open watch: one more reason it is off unless allowed.
        """
        if is_reserved_name(name):
            return "reserved_name"
        if identity.peer_name is not None:
            if self.owner(name) != identity.peer_name:
                return "watch_not_own_name"
            if name != identity.peer_name and not SESSION_LABEL.fullmatch(name[len(identity.peer_name) + 1:]):
                return "invalid_session_label"
        if identity.shared and len(name) > MAX_NAME_LENGTH:
            return "invalid_session_label"
        if identity.shared and self.owner(name) is not None:
            return "watch_not_own_name"
        return None

    @staticmethod
    def allows(role: str, message_type: str | None) -> bool:
        return message_type in ALLOWED_MESSAGE_TYPES[role]
