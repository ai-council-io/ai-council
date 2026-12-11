"""Geo-restriction check for Anthropic Claude API.

Checks whether the host is in a region where Claude API usage is restricted
(countries under comprehensive US sanctions + Anthropic ToS restrictions).

What it does not do, first:

* It cannot tell a slow link from a dead one before ``_CHECK_DEADLINE_SECONDS``
  has passed. A link on which no provider answers within that window rejects
  every turn without a cached verdict, by design.
* The wait is paid by the turn that misses the cache: on a healthy link a
  fraction of a second, on a slow one as long as the fastest provider takes,
  on a dead one the whole deadline before the rejection.
* It sees the country of the host's egress, nothing else. Routing that sends
  the providers and Anthropic out through different exits makes the verdict
  describe a path the model traffic does not take.

Policy: **fail-closed**.  When no provider gives a usable answer in time we
reject the message with a typed reason instead of silently allowing it
through — matches the architecture's "safe default" stance per the
knowledge entry `claude-code-bridge-architecture`.  A short-lived
in-memory cache (TTL ``_CACHE_TTL_SECONDS``) reduces 3rd-party traffic:
one successful check covers every message in the window so an active
chat doesn't burn an HTTP round trip per turn.

A live check asks one provider and adds the next beside it whenever nobody has
answered for ``_HEDGE_AFTER_SECONDS`` or a provider has just failed; the first
definitive verdict wins and the rest are cancelled. So a healthy link asks a
single provider, and a slow one ends up waiting on all of them at once, each
for as long as the deadline allows (2026-10-01: providers answered in 3-7 s
behind a slow egress tunnel, and the earlier 2 s per provider, one after
another, rejected every turn).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)


# How long a successful geo result stays in cache before the next live
# check.  5 minutes is a balance: long enough that an active chat
# doesn't hammer the providers per turn (90+ requests/turn → 1
# request / 5 min), short enough that a VPN flip is detected before
# the user has done meaningful work.
_CACHE_TTL_SECONDS: float = 300.0

# How long one live check may take in total. The first definitive answer ends it
# early; when none arrives in this window the check fails closed. Every request
# may run for the whole window, so a provider that answers slowly still counts.
# Measured 2026-10-01 on production behind a slow egress tunnel: providers
# answered in 3.1-6.7 s; with the earlier 2 s per provider none ever did.
_CHECK_DEADLINE_SECONDS: float = 15.0

# A provider that has not answered after this long gets company: the next one
# starts beside it and the slow one keeps running. On a healthy link the first
# provider answers well inside this and is the only one asked.
_HEDGE_AFTER_SECONDS: float = 1.5

# ISO 3166-1 alpha-2 codes for restricted regions
# Source: Anthropic ToS + comprehensive US sanctions
RESTRICTED_COUNTRIES: frozenset[str] = frozenset({
    "CU",  # Cuba
    "IR",  # Iran
    "KP",  # North Korea
    "SY",  # Syria
    "RU",  # Russia
    "BY",  # Belarus
})

# Geo-IP providers (tried in order, first success wins). Mixed value
# types (str / bool / None) inside the dicts; keep the annotation
# loose to match.
_GEO_PROVIDERS: list[dict[str, str | bool | None]] = [
    {
        "url": "http://ip-api.com/json/?fields=status,message,countryCode,country,query",
        "status_field": "status",
        "status_ok": "success",
        "country_code_field": "countryCode",
        "country_name_field": "country",
        "ip_field": "query",
    },
    {
        "url": "https://ipwho.is/",
        "status_field": "success",
        "status_ok": True,
        "country_code_field": "country_code",
        "country_name_field": "country",
        "ip_field": "ip",
    },
    {
        "url": "https://freeipapi.com/api/json",
        "status_field": None,  # No status field — 200 = success
        "status_ok": None,
        "country_code_field": "countryCode",
        "country_name_field": "countryName",
        "ip_field": "ipAddress",
    },
    {
        # {"country":"FR","country_3":"FRA","ip":"...","name":"France"}
        "url": "https://get.geojs.io/v1/ip/country.json",
        "status_field": None,
        "status_ok": None,
        "country_code_field": "country",
        "country_name_field": "name",
        "ip_field": "ip",
    },
    {
        # {"ip":"...","country":"FR"} — code only; name falls back to the code.
        "url": "https://api.country.is/",
        "status_field": None,
        "status_ok": None,
        "country_code_field": "country",
        "country_name_field": "country",
        "ip_field": "ip",
    },
    {
        # {"ip":"...","country":"FR",...} — code only; name falls back to the code.
        "url": "https://ipinfo.io/json",
        "status_field": None,
        "status_ok": None,
        "country_code_field": "country",
        "country_name_field": "country",
        "ip_field": "ip",
    },
]

@dataclass(frozen=True)
class GeoCheckResult:
    """Result of a geo-restriction check."""

    allowed: bool
    country_code: str
    country_name: str
    ip: str
    reason: str


def is_country_restricted(country_code: str) -> bool:
    """Check if a country code is in the restricted list."""
    if not country_code:
        return False
    return country_code.upper() in RESTRICTED_COUNTRIES


# Hosts that ARE Anthropic's own service.  Matched on the host and any
# subdomain of it, so ``api.anthropic.com`` and a future regional host both
# count.
_ANTHROPIC_HOST_SUFFIXES: tuple[str, ...] = (
    "anthropic.com",
    "claude.com",
)

# Letters, digits, dot, hyphen -- plus ':' so a bracketed IPv6 literal, which
# ``urlsplit`` returns unbracketed, still reads as a host.
_HOST_SHAPE = re.compile(r"[A-Za-z0-9.:-]+")


def targets_anthropic_api(base_url: str | None) -> bool:
    """Whether ``base_url`` sends inference traffic to Anthropic itself.

    **Fail-closed**, in three places, because "we could not tell" must never
    read as "somebody else serves this": an unset or empty value means the
    CLI's own default (Anthropic), and a value we cannot parse into a host is
    treated as Anthropic too.  Only a URL that demonstrably names some other
    host turns the region check off.
    """
    if base_url is None:
        return True
    candidate = base_url.strip()
    if not candidate:
        return True
    # A bare ``host`` or ``host:port`` has no scheme, and urlsplit would read
    # it as a path with no hostname — which would fail closed for a value that
    # is really a third-party gateway.  Give it a scheme so the host is seen.
    if "://" not in candidate:
        candidate = f"https://{candidate}"
    try:
        host = urlsplit(candidate).hostname
    except ValueError:
        return True
    if not host:
        return True
    # ``urlsplit`` does not validate: given "not a url at all", it hands back
    # the whole phrase as a hostname, which matches no Anthropic suffix and
    # would therefore switch the region check OFF for a typo. A value that is
    # not shaped like a host is unreadable, and unreadable fails closed.
    if not _HOST_SHAPE.fullmatch(host):
        return True
    host = host.lower().rstrip(".")
    return any(
        host == suffix or host.endswith(f".{suffix}")
        for suffix in _ANTHROPIC_HOST_SUFFIXES
    )


def region_check_applies(env: Mapping[str, str] | None = None) -> bool:
    """Whether this deployment has to run the region check at all.

    The restriction exists to honour **Anthropic's** regional terms, so it
    applies exactly when the runtime calls Anthropic.  A deployment pointed at
    its own Anthropic-compatible gateway (``ANTHROPIC_BASE_URL`` in the ``env`` block of the service
    user's Claude Code settings — a corporate proxy, a regional provider) never reaches Anthropic, so
    there is nothing for the check to protect and gating it only blocks a
    customer who did everything right.

    Deliberately DERIVED rather than an on/off setting.  A switch would have to
    be found and turned on by every such operator before the chat worked at
    all, and one nobody is told about is indistinguishable from a broken
    product — measured 2026-09-02 on a customer install whose gateway answered
    correctly while every chat turn was rejected for the host's region.

    Scope: only base-URL redirection is considered.  Bedrock/Vertex routing
    (``CLAUDE_CODE_USE_BEDROCK`` / ``CLAUDE_CODE_USE_VERTEX``) still serves
    Anthropic models under Anthropic's terms, so it is left gated on purpose.
    """
    source = os.environ if env is None else env
    return targets_anthropic_api(source.get("ANTHROPIC_BASE_URL"))


async def _try_provider(client: httpx.AsyncClient, provider: dict) -> GeoCheckResult | None:
    """Try a single geo-IP provider. Returns result or None on failure.

    EVERY non-success path logs WHY at INFO — a silent ``return None`` was the
    observability gap behind the 2026-06-30 confusion (logs showed one provider
    attempt, not all): a provider that raised before a response left no trace, so
    it looked like it was never tried. Now each attempt's outcome is visible.
    """
    url = provider["url"]
    started = time.monotonic()
    try:
        response = await client.get(url)
        if response.status_code != 200:
            logger.info("geo provider %s: HTTP %s — skipping", url, response.status_code)
            return None

        data = response.json()

        # Check status field if provider has one
        status_field = provider.get("status_field")
        if status_field is not None:
            expected = provider["status_ok"]
            actual = data.get(status_field)
            if actual != expected:
                logger.info(
                    "geo provider %s: status=%r (expected %r) — skipping",
                    url, actual, expected,
                )
                return None

        country_code = data.get(provider["country_code_field"], "")
        # Code-only providers (api.country.is / ipinfo) carry no separate name —
        # fall back to the code so the result + reason message stay populated.
        country_name = data.get(provider["country_name_field"], "") or country_code
        ip = data.get(provider["ip_field"], "")

        if not country_code:
            logger.info("geo provider %s: no country code in response — skipping", url)
            return None

        if is_country_restricted(country_code):
            reason = (
                f"Claude API is not available in {country_name} ({country_code}). "
                f"This region is restricted under Anthropic's Terms of Service."
            )
            logger.warning("Geo check BLOCKED: %s (%s) from IP %s", country_name, country_code, ip)
            return GeoCheckResult(
                allowed=False, country_code=country_code, country_name=country_name,
                ip=ip, reason=reason,
            )

        logger.info("geo provider %s: %s (%s) — allowed", url, country_name, country_code)
        return GeoCheckResult(
            allowed=True, country_code=country_code, country_name=country_name,
            ip=ip, reason="Region allowed",
        )

    except Exception as exc:
        # The type is the information: an httpx timeout stringifies to "", and a
        # bare "request failed ()" cannot be told apart from a refusal.
        logger.info(
            "geo provider %s: request failed after %.1f s (%s: %s) — skipping",
            url, time.monotonic() - started, type(exc).__name__, exc,
        )
        return None


async def _first_answer(
    client: httpx.AsyncClient, providers: list[dict[str, str | bool | None]],
) -> GeoCheckResult | None:
    """Return the first definitive verdict any provider gives, or ``None`` when none did in time.

    One provider starts at once. Whenever no request has finished for
    ``_HEDGE_AFTER_SECONDS``, or one has just failed, the next provider starts
    beside the ones still running. The first allowed-or-blocked result wins and
    every request still in flight is cancelled; ``None`` means nobody gave a
    usable answer within ``_CHECK_DEADLINE_SECONDS``.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _CHECK_DEADLINE_SECONDS
    waiting = list(providers)
    running: set[asyncio.Task[GeoCheckResult | None]] = set()
    try:
        while waiting or running:
            if waiting:
                running.add(asyncio.create_task(_try_provider(client, waiting.pop(0))))
            left = deadline - loop.time()
            if left <= 0:
                return None
            done, running = await asyncio.wait(
                running,
                timeout=min(left, _HEDGE_AFTER_SECONDS) if waiting else left,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                result = task.result()
                if result is not None:
                    return result
        return None
    finally:
        for task in running:
            task.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)


# Process-wide cache.  Single entry — the bridge runs one geo identity
# per process, so we don't key by anything.  ``time.monotonic`` is
# immune to wall-clock jumps (NTP adjustment, suspend/resume).
_cached_result: GeoCheckResult | None = None
_cached_at: float = 0.0

# Round-robin start index. Each LIVE check (cache miss) begins at a different
# provider and advances this, so we don't hammer the same provider first on every
# check — load is spread and one slow/rate-limiting provider isn't always the
# critical path. "First success wins" still applies within a check.
_rr_start: int = 0


def _clear_cache_for_tests() -> None:
    """Test hook — drop the cached result + round-robin state so each test starts fresh."""
    global _cached_result, _cached_at, _rr_start
    _cached_result = None
    _cached_at = 0.0
    _rr_start = 0


async def check_region(*, use_cache: bool = True) -> GeoCheckResult:
    """Check the host's region against Anthropic's restricted list.

    Asks the geo-IP providers through ``_first_answer``: one at a time while
    they answer promptly, all of them at once when they do not, within
    ``_CHECK_DEADLINE_SECONDS``.

    **Fail-closed**: if no provider gives usable data in that window, the
    message is rejected with a typed reason (``allowed=False``,
    ``country_code=""``).  This matches the architecture's safe-default
    stance — a momentary outage of the 3rd-party APIs must NOT silently
    let restricted regions through.

    Args:
        use_cache: When True (default), reuse a cached result for
            ``_CACHE_TTL_SECONDS``.  Callers that want a real round
            trip (e.g. periodic re-verification) pass False.
    """
    global _cached_result, _cached_at, _rr_start

    if use_cache and _cached_result is not None:
        age = time.monotonic() - _cached_at
        if age < _CACHE_TTL_SECONDS:
            return _cached_result

    # Round-robin: start this live check at a rotating provider and add the rest
    # in order, wrapping around. Advance the index so the NEXT live check starts
    # elsewhere — on a healthy link only the first is asked, so this spreads load.
    n = len(_GEO_PROVIDERS)
    start = _rr_start % n
    _rr_start = (_rr_start + 1) % n
    ordered = _GEO_PROVIDERS[start:] + _GEO_PROVIDERS[:start]

    # ``follow_redirects=True`` is REQUIRED: providers move endpoints behind a
    # 30x (freeipapi.com now 302-redirects ``/api/json``). httpx does NOT follow
    # redirects by default, so without this a REACHABLE provider that returns a
    # 302 is scored as a failure (status != 200) — and if it was the only one up,
    # the whole check fails closed and locks the user out (observed 2026-06-30:
    # freeipapi 302 + the other two momentarily unreachable → spurious rejection).
    # The client never cuts a request shorter than the check is willing to wait:
    # the deadline is enforced by ``_first_answer``, which cancels what is left.
    async with httpx.AsyncClient(
        timeout=_CHECK_DEADLINE_SECONDS, follow_redirects=True,
    ) as client:
        result = await _first_answer(client, ordered)
    if result is not None:
        # A blocked result is definitive too, so it is cached as well —
        # re-checking won't unblock a sanctioned region without a VPN.
        _cached_result = result
        _cached_at = time.monotonic()
        return result

    # No usable answer in time — fail-closed (architecture says "reject on
    # provider outage" — `claude-code-bridge-architecture`).  We do NOT
    # cache the failure: the very next attempt should try the providers
    # again so a transient outage doesn't lock the user out for the
    # whole TTL.
    logger.warning(
        "No geo-IP provider gave a usable answer within %.0f s (%d providers) — "
        "rejecting (fail-closed). See the per-provider INFO lines above for why each failed.",
        _CHECK_DEADLINE_SECONDS, n,
    )
    return GeoCheckResult(
        allowed=False, country_code="", country_name="", ip="",
        reason=(
            "Region check unavailable — no geo-IP provider gave a usable answer "
            f"within {_CHECK_DEADLINE_SECONDS:.0f} s. The bridge fails closed: "
            "requests are rejected until region can be determined. Retry in a "
            "few seconds, or check the host's outbound network connectivity to "
            "the geo-IP providers."
        ),
    )
