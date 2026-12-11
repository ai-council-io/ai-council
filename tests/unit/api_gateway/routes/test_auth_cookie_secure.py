"""Auth cookies honour ``settings.cookie_secure`` (T10.2).

Both the refresh cookie and the T10.3 preview-access cookie must carry the
``Secure`` attribute exactly when the deployment serves over HTTPS
(``AI_COUNCIL_COOKIE_SECURE=true``). Before T10.2 these were hard-coded
``secure=False``, which would have leaked the cookie over an HTTP downgrade
in a TLS deployment — this pins the flag to the setting so that can't
regress.
"""
from __future__ import annotations

import pytest
from api_gateway.config import settings
from api_gateway.routes.auth import (
    PREVIEW_ACCESS_COOKIE,
    REFRESH_COOKIE,
    _set_preview_access_cookie,
    _set_refresh_cookie,
)
from fastapi import Response


@pytest.mark.parametrize(
    ("helper", "cookie_name"),
    [
        (_set_refresh_cookie, REFRESH_COOKIE),
        (_set_preview_access_cookie, PREVIEW_ACCESS_COOKIE),
    ],
)
@pytest.mark.parametrize("secure", [True, False])
def test_cookie_secure_follows_setting(
    helper: object, cookie_name: str, secure: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "cookie_secure", secure)
    response = Response()

    helper(response, "tok-abc")  # type: ignore[operator]

    set_cookie = response.headers["set-cookie"]
    assert cookie_name in set_cookie
    # ``Secure`` present iff the setting is on; httponly is always on.
    assert ("secure" in set_cookie.lower()) is secure
    assert "httponly" in set_cookie.lower()
