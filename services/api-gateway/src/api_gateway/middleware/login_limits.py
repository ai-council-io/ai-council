"""How often a password sign-in may be tried (OC-6.11).

Two limits, both checked before state-service is asked — a refused attempt costs no hash:

- failed attempts for one e-mail from one client address (``login_failure_rate_limit``): stops a
  guesser and never the person who knows the password, because a sign-in that succeeds is not
  counted;
- every attempt from one client address (``login_rate_limit``): what one address can make the
  installation spend on hashing.

The address is ``client_address``. The e-mail enters the key as a digest of its lower-case form,
so the limiter's storage holds no mail address.

What this does not do: share the count between gateway processes or keep it across a restart —
it lives in this process's limiter storage.
"""

from __future__ import annotations

import hashlib
import math
import time
from typing import TYPE_CHECKING, NoReturn

from fastapi import HTTPException, status
from limits import parse

from api_gateway.config import settings
from api_gateway.middleware.rate_limit import client_address, limiter

if TYPE_CHECKING:
    from limits import RateLimitItem
    from starlette.requests import HTTPConnection

_FAILED = "login-failed"
_ANY = "login"


def _email_key(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]


def _refuse(sentence: str, item: RateLimitItem, *identifiers: str) -> NoReturn:
    reset_at, _ = limiter.limiter.get_window_stats(item, *identifiers)
    seconds = max(1, math.ceil(reset_at - time.time()))
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail=f"{sentence} Try again in {seconds} s.",
        headers={"Retry-After": str(seconds)},
    )


def admit_sign_in(request: HTTPConnection, email: str) -> None:
    """Raise 429 when this address may not try to sign in now, as this e-mail or at all."""
    address = client_address(request)
    failed = parse(settings.login_failure_rate_limit)
    if not limiter.limiter.test(failed, _FAILED, address, _email_key(email)):
        _refuse("Too many failed sign-in attempts for this account from your address.", failed,
                _FAILED, address, _email_key(email))
    attempts = parse(settings.login_rate_limit)
    if not limiter.limiter.hit(attempts, _ANY, address):
        _refuse("Too many sign-in attempts from your address.", attempts, _ANY, address)


def count_failed_sign_in(request: HTTPConnection, email: str) -> None:
    """Count one refused password for this e-mail from this address."""
    limiter.limiter.hit(parse(settings.login_failure_rate_limit), _FAILED, client_address(request), _email_key(email))
