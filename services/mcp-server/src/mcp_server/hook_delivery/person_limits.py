"""A person's context-delivery limits as the hook routes apply them: one number per channel (ADR-149).

## What this does NOT do

- **Count what a session received.** The hook on the person's machine keeps that count
  (`delivered-chars`, charged by `delivery::charge` in `council-hooks/src/delivery.rs`) and sends it with every
  request as ``spent_chars``: the session is the machine's, the server only does the arithmetic
  (HK-D2). A count the hook could not read arrives as 0, so the total then bounds nothing.
- **See a limit saved less than a minute ago.** Limits are read once per `CACHE_TTL_S` per
  credential — the promise of Profile → Context delivery ("running sessions pick them up within a
  minute"). A caller may ask for a fresher read (``limits_max_age_s``), never for an older one.
- **Bound what an agent asks for itself.** MCP tool answers (`brief_me_on`, `get_knowledge`, …)
  keep their own response budgets; these limits govern only what the hooks push unasked.
- **Count tokens.** Every number is in CHARACTERS, the unit the hook channels were measured to
  count.

## What it does

The limits are the person's own settings (``users.settings.context_delivery``), answered by
``GET /api/v1/profile/context-delivery``. Each key is ``null`` (no limit — the product default,
and what an unreadable answer means too), ``0`` (the channel is off) or a positive cap. The cap a
channel gets is the smaller of its own limit and what is left of ``session_total``.

The cache is process-wide and keyed by the caller's credential: it answers "what are THIS
person's limits", which only the person (or their administrator) changes, through the gateway.
No session's request changes what another credential reads.
"""

from __future__ import annotations

import hashlib
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

#: The channels a person can cap, by the gateway's own key names (`ContextDeliveryLimits`).
CHANNELS = ("rules_per_prompt", "rulebook_at_start", "file_conventions", "file_knowledge")
SESSION_TOTAL = "session_total"

#: The one key in MINUTES, not characters (ADR-157): how long an entry this reader was handed is
#: withheld rather than sent again in full. It caps nothing; the file route hands it to
#: `context-for-path` as it is. Absent means the installation's window; 0 means never withhold.
REDELIVERY_WINDOW = "knowledge_redelivery_minutes"

KEYS = (*CHANNELS, SESSION_TOTAL, REDELIVERY_WINDOW)

#: Below this much left, a session's total counts as SPENT. A remainder smaller than the smallest
#: limit a person can set carries no rule and not even the account of one, so a channel handed it
#: would print nothing — and "nothing" would read as "nothing applies", never as "spent". It is
#: the gateway's `CONTEXT_DELIVERY_MIN_CHARS` (held by a contract test).
SPENT_BELOW = 500

#: How long one read of a person's limits answers for them.
CACHE_TTL_S = 60.0

#: How many credentials the cache holds; the one read longest ago leaves first.
CACHE_ENTRIES = 4096


@dataclass(frozen=True)
class DeliveryFacts:
    """What a hook is told about the person's limits beside a render."""

    #: What is left of the person's session total is spent: nothing was rendered, and the hook
    #: says so to the agent once.
    session_spent: bool
    #: The person has set at least one context-delivery setting, so the hook keeps the session's
    #: count of what it hands over; without one the count is not kept (the default costs nothing).
    person_has_limits: bool

    def to_wire(self) -> dict[str, object]:
        return {"session_spent": self.session_spent, "person_has_limits": self.person_has_limits}


@dataclass(frozen=True)
class DeliveryLimits:
    """The person's usable settings: each key carries a whole number ≥ 0, or is absent (no limit)."""

    values: Mapping[str, int] = field(default_factory=dict)

    @classmethod
    def from_profile(cls, raw: object) -> DeliveryLimits:
        """The settings in the gateway's answer; anything that is not a usable number reads as "no limit"."""
        if not isinstance(raw, dict):
            return NO_LIMITS
        # bool is an int in Python, and `true` is not a number of characters.
        return cls({key: value for key in KEYS
                    if isinstance(value := raw.get(key), int) and not isinstance(value, bool) and value >= 0})

    @property
    def any_set(self) -> bool:
        return bool(self.values)

    @property
    def redelivery_window_minutes(self) -> int | None:
        return self.values.get(REDELIVERY_WINDOW)

    def left(self, spent: int) -> int | None:
        """What is left of the session total after ``spent`` characters; 0 once it is spent."""
        total = self.values.get(SESSION_TOTAL)
        if total is None:
            return None
        remainder = total - max(0, spent)
        return remainder if remainder >= SPENT_BELOW else 0

    def cap(self, channel: str, spent: int) -> int | None:
        """The channel's cap: the smaller of its own limit and what is left of the total."""
        if channel not in CHANNELS:
            raise ValueError(f"unknown context-delivery channel {channel!r}; one of {', '.join(CHANNELS)}")
        caps = [c for c in (self.values.get(channel), self.left(spent)) if c is not None]
        return min(caps) if caps else None

    def facts(self, spent: int) -> DeliveryFacts:
        return DeliveryFacts(session_spent=self.left(spent) == 0, person_has_limits=self.any_set)


NO_LIMITS = DeliveryLimits()


@dataclass(frozen=True)
class ReaderAccount:
    """What a hook says about its session beside a render request."""

    #: Characters the hooks have handed this session so far, by the hook's own count.
    spent: int = 0
    #: The oldest read of the person's limits the caller accepts; ``None``: the cache's own minute.
    max_age_s: int | None = None


def account_from_wire(body: Mapping[str, object]) -> ReaderAccount:
    """The account a hook's JSON body carries; a malformed one raises, naming the field."""
    spent = body.get("spent_chars", 0)
    if not _is_count(spent):
        raise ValueError("spent_chars must be a non-negative integer")
    max_age = body.get("limits_max_age_s")
    if max_age is not None and not _is_count(max_age):
        raise ValueError("limits_max_age_s must be a non-negative integer or absent")
    return ReaderAccount(spent=spent, max_age_s=max_age)  # type: ignore[arg-type]


def _is_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


class LimitsCache:
    """A person's limits, read at most once per `CACHE_TTL_S` per credential.

    A read that fails — the gateway down, a refusal, an answer that is not JSON — is "no limits",
    the product default, logged with its cause and held for the same minute: an outage then costs
    one attempt a minute, not one per hook (the behaviour the hooks' own cache had).
    """

    def __init__(
        self, *, ttl_s: float = CACHE_TTL_S, entries: int = CACHE_ENTRIES,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl_s, self._entries, self._clock = ttl_s, entries, clock
        self._held: OrderedDict[str, tuple[float, DeliveryLimits]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._held)

    async def read(
        self, credential: str, fetch: Callable[[], Awaitable[object]], *, max_age_s: float | None = None,
    ) -> DeliveryLimits:
        """The limits of the person whose ``credential`` this is, fetched when the held read is too old."""
        key = hashlib.sha256(credential.encode("utf-8")).hexdigest()
        oldest = self._ttl_s if max_age_s is None else min(max_age_s, self._ttl_s)
        now = self._clock()
        held = self._held.get(key)
        if held is not None and now - held[0] < oldest:
            return held[1]
        try:
            limits = DeliveryLimits.from_profile(await fetch())
        except Exception:  # noqa: BLE001 — any failure is the default, and its cause is logged
            logger.warning("could not read the caller's context-delivery limits; no personal limits applied",
                           exc_info=True)
            limits = NO_LIMITS
        self._held[key] = (now, limits)
        self._held.move_to_end(key)
        while len(self._held) > self._entries:
            self._held.popitem(last=False)
        return limits
