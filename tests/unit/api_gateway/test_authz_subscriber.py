"""Tests for the gateway authz cache-invalidation subscriber (ADR-041, phase 2.3.b)."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

from ai_council_shared.authz_events import (
    decode_permissions_changed,
    encode_permissions_changed,
)
from api_gateway.authz_subscriber import handle_permissions_changed


class TestEncodeDecode:
    def test_roundtrip(self) -> None:
        assert decode_permissions_changed(encode_permissions_changed("c", "u")) == ("c", "u")
        assert decode_permissions_changed(encode_permissions_changed("c")) == ("c", "")

    def test_malformed_and_missing_company(self) -> None:
        assert decode_permissions_changed(b"garbage {") is None
        assert decode_permissions_changed(json.dumps({"user_id": "u"}).encode()) is None
        assert decode_permissions_changed(json.dumps([1, 2]).encode()) is None


class TestHandlePermissionsChanged:
    def test_user_scoped_invalidate(self) -> None:
        cache = MagicMock()
        handle_permissions_changed(encode_permissions_changed("c-1", "u-1"), cache)
        cache.invalidate.assert_called_once_with("u-1", "c-1")
        cache.invalidate_company.assert_not_called()

    def test_company_wide_invalidate(self) -> None:
        cache = MagicMock()
        handle_permissions_changed(encode_permissions_changed("c-1"), cache)
        cache.invalidate_company.assert_called_once_with("c-1")
        cache.invalidate.assert_not_called()

    def test_malformed_ignored(self) -> None:
        cache = MagicMock()
        handle_permissions_changed(b"not json {", cache)
        cache.invalidate.assert_not_called()
        cache.invalidate_company.assert_not_called()
