"""Limits of the Bridge: message size, per-connection rate, stored messages per peer."""

import time
from collections.abc import Callable
from dataclasses import dataclass

from config_loader import (
    DEFAULT_MAX_CONNECTIONS,
    DEFAULT_MAX_CONNECTIONS_PER_TOKEN,
    DEFAULT_MAX_MESSAGE_BYTES,
    DEFAULT_MAX_STORED_PER_PEER,
    DEFAULT_MAX_UNREAD_BYTES_PER_PEER,
    DEFAULT_MAX_UNREAD_PER_PEER,
    DEFAULT_RATE_PER_SECOND,
    STORED_PER_MACHINE_FACTOR,
    UNREAD_RESERVE_DIVISOR,
)


@dataclass(frozen=True)
class Limits:
    max_message_bytes: int = DEFAULT_MAX_MESSAGE_BYTES
    rate_per_second: float = DEFAULT_RATE_PER_SECOND
    # Messages a connection may send at once before the rate applies
    rate_burst: int = int(DEFAULT_RATE_PER_SECOND)
    # Per sender; the oldest are deleted beyond it. 0 = no cap
    max_stored_per_peer: int = DEFAULT_MAX_STORED_PER_PEER
    # Per recipient: undelivered direct messages waiting for it to come
    # online. A send beyond either is refused (recipient_queue_full)
    max_unread_per_peer: int = DEFAULT_MAX_UNREAD_PER_PEER
    max_unread_bytes_per_peer: int = DEFAULT_MAX_UNREAD_BYTES_PER_PEER
    # Over all sender names of one token (every session label of a machine),
    # so that new labels do not buy new room. 0 = no cap, None = derived
    max_stored_per_machine: int | None = None
    # What one sender may still queue for a recipient whose queue others have
    # filled. 0 = nothing, None = derived
    max_unread_reserved_per_sender: int | None = None
    max_unread_reserved_bytes_per_sender: int | None = None
    # Authenticated connections; 0 = no limit
    max_connections: int = DEFAULT_MAX_CONNECTIONS
    max_connections_per_token: int = DEFAULT_MAX_CONNECTIONS_PER_TOKEN

    @property
    def stored_per_machine(self) -> int:
        if self.max_stored_per_machine is None:
            return self.max_stored_per_peer * STORED_PER_MACHINE_FACTOR
        return self.max_stored_per_machine

    @property
    def unread_reserve(self) -> tuple[int, int]:
        """(messages, bytes) reserved for each sender."""
        count, size = self.max_unread_reserved_per_sender, self.max_unread_reserved_bytes_per_sender
        return (
            self.max_unread_per_peer // UNREAD_RESERVE_DIVISOR if count is None else count,
            self.max_unread_bytes_per_peer // UNREAD_RESERVE_DIVISOR if size is None else size,
        )


class TokenBucket:
    """Allows capacity messages at once, refilled at rate per second."""

    def __init__(self, rate: float, capacity: int, clock: Callable[[], float] = time.monotonic):
        if rate <= 0 or capacity < 1:
            raise ValueError("TokenBucket needs a positive rate and a capacity of at least 1")
        self._rate = rate
        self._capacity = float(capacity)
        self._tokens = float(capacity)
        self._clock = clock
        self._last = clock()

    def allow(self) -> bool:
        now = self._clock()
        # A clock that goes back adds nothing
        elapsed = max(0.0, now - self._last)
        self._last = max(self._last, now)
        self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
        if self._tokens >= 1:
            self._tokens -= 1
            return True
        return False
