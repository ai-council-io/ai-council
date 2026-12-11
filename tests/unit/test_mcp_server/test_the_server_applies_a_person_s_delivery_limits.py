"""A person's context-delivery limits become one number per hook channel on the server (ADR-149).

The limits are the person's own settings (``users.settings.context_delivery``), answered by
``GET /api/v1/profile/context-delivery``. Since HK-1.2 (step 4b) mcp-server reads them with the
hook's own token and is the one place that turns them, and the session's running count the hook
sends (``spent_chars``), into a number per channel — so the hook routes cannot disagree about it.

Unset (``null``) is the product default and means "no limit": the channel keeps its own ceiling.
A number is a hard cap in characters; ``0`` switches the channel off. ``session_total`` caps
everything the hooks hand one session, together.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

import pytest
from mcp_server.hook_delivery.person_limits import (
    CACHE_TTL_S,
    CHANNELS,
    NO_LIMITS,
    SPENT_BELOW,
    DeliveryLimits,
    LimitsCache,
    account_from_wire,
)


def _limits(**values: object) -> DeliveryLimits:
    return DeliveryLimits.from_profile(values)


class TestNoLimitIsTheDefault:
    @pytest.mark.parametrize("channel", CHANNELS)
    def test_all_null_means_unlimited(self, channel: str) -> None:
        limits = _limits(**dict.fromkeys(CHANNELS), session_total=None)
        assert limits.cap(channel, spent=0) is None
        assert limits.left(spent=0) is None
        assert not limits.any_set

    @pytest.mark.parametrize("profile", ["", "not json", [], {"rules_per_prompt": "x"}, None, 7])
    def test_an_unreadable_answer_means_unlimited(self, profile: object) -> None:
        """No readable limits is the product default, never an accidental zero."""
        limits = DeliveryLimits.from_profile(profile)
        assert limits == NO_LIMITS
        assert limits.cap("rules_per_prompt", spent=0) is None


class TestAChannelLimit:
    @pytest.mark.parametrize("channel", CHANNELS)
    def test_the_channel_reads_its_own_value(self, channel: str) -> None:
        others = {c: 777 for c in CHANNELS if c != channel}
        assert _limits(**others, **{channel: 2500}).cap(channel, spent=0) == 2500

    def test_zero_switches_the_channel_off(self) -> None:
        assert _limits(rules_per_prompt=0).cap("rules_per_prompt", spent=0) == 0

    def test_a_channel_nobody_defined_is_refused(self) -> None:
        """A misspelled channel would read as "no limit" — the default, which looks healthy."""
        with pytest.raises(ValueError, match="channel"):
            _limits(rules_per_prompt=600).cap("rules_per_promt", spent=0)


class TestTheSessionTotal:
    def test_the_remainder_caps_an_unlimited_channel(self) -> None:
        assert _limits(session_total=10_000).cap("rulebook_at_start", spent=3000) == 7000

    def test_the_smaller_of_channel_and_remainder_wins(self) -> None:
        limits = _limits(session_total=10_000, file_knowledge=2000)
        assert limits.cap("file_knowledge", spent=0) == 2000
        assert limits.cap("file_knowledge", spent=9000) == 1000

    def test_an_exhausted_session_reads_zero_and_says_so(self) -> None:
        limits = _limits(session_total=1000)
        assert not limits.facts(spent=0).session_spent
        assert limits.cap("rules_per_prompt", spent=1500) == 0
        assert limits.facts(spent=1500).session_spent

    def test_a_remainder_too_small_to_carry_anything_counts_as_spent(self) -> None:
        """Otherwise a channel handed 300 characters prints nothing, and "nothing" reads as
        "nothing applies" — the total would run out without ever being announced."""
        limits = _limits(session_total=1000)
        assert limits.left(spent=1000 - SPENT_BELOW + 1) == 0
        assert limits.facts(spent=1000 - SPENT_BELOW + 1).session_spent
        assert limits.left(spent=1000 - SPENT_BELOW) == SPENT_BELOW, "control: the floor itself is usable"

    def test_without_a_session_total_nothing_is_ever_exhausted(self) -> None:
        limits = _limits(rules_per_prompt=500)
        assert not limits.facts(spent=999_999).session_spent
        assert limits.cap("rules_per_prompt", spent=999_999) == 500


class TestTheRedeliveryWindow:
    """Minutes, not characters (ADR-157): the server hands it to `context-for-path` as it is."""

    def test_the_person_s_window_is_read(self) -> None:
        assert _limits(knowledge_redelivery_minutes=90).redelivery_window_minutes == 90

    def test_a_zero_window_is_zero_not_absent(self) -> None:
        """0 is "never withhold"; read as absent it would restore the installation's window."""
        assert _limits(knowledge_redelivery_minutes=0).redelivery_window_minutes == 0

    @pytest.mark.parametrize("bad", [True, -5, "60", 1.5], ids=["bool", "negative", "string", "fraction"])
    def test_a_window_that_is_not_whole_minutes_is_absent(self, bad: object) -> None:
        assert _limits(knowledge_redelivery_minutes=bad).redelivery_window_minutes is None

    def test_the_window_caps_no_channel(self) -> None:
        limits = _limits(knowledge_redelivery_minutes=5)
        assert all(limits.cap(channel, spent=10**9) is None for channel in CHANNELS)


class TestWhatTheHookIsTold:
    def test_a_person_with_no_limits_is_told_so(self) -> None:
        facts = NO_LIMITS.facts(spent=10**9)
        assert facts.to_wire() == {"session_spent": False, "person_has_limits": False}

    @pytest.mark.parametrize("key", [*CHANNELS, "session_total", "knowledge_redelivery_minutes"])
    def test_any_setting_makes_the_hook_count(self, key: str) -> None:
        """The hook keeps the session's count only while a person has a setting: the default
        costs nothing, and a total switched on later counts from then (ADR-149)."""
        assert _limits(**{key: 900}).facts(spent=0).person_has_limits


class TestTheAccountTheHookSends:
    def test_an_account_naming_nothing_has_spent_nothing(self) -> None:
        account = account_from_wire({})
        assert (account.spent, account.max_age_s) == (0, None)

    def test_the_hook_s_count_and_freshness_are_read(self) -> None:
        account = account_from_wire({"spent_chars": 4200, "limits_max_age_s": 0})
        assert (account.spent, account.max_age_s) == (4200, 0)

    @pytest.mark.parametrize(("body", "field"), [
        ({"spent_chars": -1}, "spent_chars"),
        ({"spent_chars": True}, "spent_chars"),
        ({"spent_chars": "12"}, "spent_chars"),
        ({"limits_max_age_s": -5}, "limits_max_age_s"),
        ({"limits_max_age_s": False}, "limits_max_age_s"),
    ])
    def test_a_malformed_account_is_refused_by_name(self, body: dict[str, object], field: str) -> None:
        with pytest.raises(ValueError, match=field):
            account_from_wire(body)


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Profile:
    """The gateway's answer, counted, or its refusal."""

    def __init__(self, answer: object = None) -> None:
        self.answer: object = answer if answer is not None else {"rules_per_prompt": 1500}
        self.asked = 0

    def fetch(self) -> Callable[[], Awaitable[object]]:
        async def ask() -> object:
            self.asked += 1
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer
        return ask


def _read(cache: LimitsCache, credential: str, profile: _Profile, *, max_age_s: float | None = None) -> DeliveryLimits:
    return asyncio.run(cache.read(credential, profile.fetch(), max_age_s=max_age_s))


class TestTheCache:
    """Profile → Context delivery promises a saved limit reaches running sessions within a minute;
    the hooks fire on every prompt and every Read, so each credential is asked once a minute."""

    def test_a_credential_is_asked_once_a_minute(self) -> None:
        clock, profile = _Clock(), _Profile()
        cache = LimitsCache(clock=clock)
        for _ in range(3):
            assert _read(cache, "Bearer a", profile).cap("rules_per_prompt", spent=0) == 1500
        assert profile.asked == 1
        clock.now += CACHE_TTL_S
        _read(cache, "Bearer a", profile)
        assert profile.asked == 2, "a minute later the limits are read again"

    def test_a_changed_limit_reaches_the_reader_within_the_minute(self) -> None:
        clock, profile = _Clock(), _Profile()
        cache = LimitsCache(clock=clock)
        _read(cache, "Bearer a", profile)
        profile.answer = {"rules_per_prompt": 0}
        clock.now += CACHE_TTL_S
        assert _read(cache, "Bearer a", profile).cap("rules_per_prompt", spent=0) == 0

    def test_each_credential_reads_its_own_limits(self) -> None:
        """Two people never share an entry: one person's limit must not narrow another's context."""
        cache = LimitsCache(clock=_Clock())
        mine, theirs = _Profile({"rules_per_prompt": 600}), _Profile({"rules_per_prompt": None})
        assert _read(cache, "Bearer mine", mine).cap("rules_per_prompt", spent=0) == 600
        assert _read(cache, "Bearer theirs", theirs).cap("rules_per_prompt", spent=0) is None

    def test_a_caller_may_ask_for_a_fresher_read_never_an_older_one(self) -> None:
        clock, profile = _Clock(), _Profile()
        cache = LimitsCache(clock=clock)
        _read(cache, "Bearer a", profile)
        _read(cache, "Bearer a", profile, max_age_s=0)
        assert profile.asked == 2, "max age 0 reads the limits on this very call"
        clock.now += CACHE_TTL_S
        _read(cache, "Bearer a", profile, max_age_s=10 * CACHE_TTL_S)
        assert profile.asked == 3, "a longer max age cannot stretch the minute the page promises"

    def test_an_unanswered_read_is_no_limits_logged_and_asked_again_a_minute_later(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        clock, profile = _Clock(), _Profile(RuntimeError("gateway down"))
        cache = LimitsCache(clock=clock)
        with caplog.at_level(logging.WARNING):
            assert _read(cache, "Bearer a", profile) == NO_LIMITS
        assert "context-delivery limits" in caplog.text and "gateway down" in caplog.text
        _read(cache, "Bearer a", profile)
        assert profile.asked == 1, "an outage costs one attempt a minute, not one per hook"
        clock.now += CACHE_TTL_S
        profile.answer = {"session_total": 5000}
        assert _read(cache, "Bearer a", profile).left(spent=0) == 5000

    def test_the_cache_holds_a_bounded_number_of_credentials(self) -> None:
        """Tokens come and go for as long as the server runs; the oldest entry leaves first."""
        cache = LimitsCache(clock=_Clock(), entries=3)
        profile = _Profile()
        for who in ("a", "b", "c", "d"):
            _read(cache, f"Bearer {who}", profile)
        assert profile.asked == 4
        _read(cache, "Bearer d", profile)
        assert profile.asked == 4, "control: a held entry is not asked again"
        _read(cache, "Bearer a", profile)
        assert profile.asked == 5, "the oldest entry was evicted"
        assert len(cache) == 3
