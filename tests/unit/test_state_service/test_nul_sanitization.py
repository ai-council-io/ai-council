"""Unit tests for the conversation/chat NUL-sanitization helpers.

PostgreSQL ``text`` columns reject a raw NUL byte and ``jsonb`` columns reject
the U+0000 code point even as an escape (``UntranslatableCharacterError:
unsupported Unicode escape sequence``). A ``tool_result`` that inlines a binary
blob (e.g. a screenshot's PNG bytes decoded to a string) carries U+0000 and,
before this guard, deterministically crashed the append RPC — wedging the
claude-bridge's FIFO outbox so every later chat row silently failed to persist.

These cover the pure helpers that enforce the storage invariant at the write
boundary; the DB-level regression (real jsonb rejection) lives in
``tests/integration/test_conversation_nul_sanitization.py``.

NUL is built via ``chr(0)`` rather than a ``\\x00`` literal so this *source
file* never itself contains a NUL byte (which Python cannot parse).
"""
from __future__ import annotations

from state_service.stored_text import _strip_nul_json, _strip_nul_text

_NUL = chr(0)


def _has_nul(obj: object) -> bool:
    """True iff U+0000 survives anywhere in a JSON-ish structure (keys included)."""
    if isinstance(obj, str):
        return _NUL in obj
    if isinstance(obj, dict):
        return any(_has_nul(k) or _has_nul(v) for k, v in obj.items())
    if isinstance(obj, list):
        return any(_has_nul(v) for v in obj)
    return False


# --- _strip_nul_text -------------------------------------------------------- #


def test_strip_nul_text_removes_nul() -> None:
    assert _strip_nul_text("a" + _NUL + "b" + _NUL + "c") == "abc"


def test_strip_nul_text_preserves_clean_string_identity() -> None:
    # No NUL → returned unchanged (and not needlessly copied).
    s = "plain text"
    assert _strip_nul_text(s) is s


def test_strip_nul_text_passes_none_through() -> None:
    assert _strip_nul_text(None) is None


def test_strip_nul_text_keeps_other_control_chars() -> None:
    # Only U+0000 is illegal for PostgreSQL text; newlines/tabs/U+FFFD are fine.
    assert _strip_nul_text("line1\n\tok�") == "line1\n\tok�"


# --- _strip_nul_json -------------------------------------------------------- #


def test_strip_nul_json_scalars_pass_through() -> None:
    assert _strip_nul_json(None) is None
    assert _strip_nul_json(42) == 42
    assert _strip_nul_json(True) is True
    assert _strip_nul_json(1.5) == 1.5


def test_strip_nul_json_strips_string_leaf() -> None:
    assert _strip_nul_json("x" + _NUL + "y") == "xy"


def test_strip_nul_json_strips_nested_values_and_keys() -> None:
    png_bytes = "�PNG\r\n\x1a\n" + _NUL * 3 + "\rIHDR" + _NUL * 2
    poisoned = {
        "tool_use_id": "toolu_1",
        "content": png_bytes,
        "is_error": False,
        "nested": [{"k" + _NUL + "ey": "v" + _NUL + "al"}, "plain", 7],
    }
    cleaned = _strip_nul_json(poisoned)
    assert not _has_nul(cleaned), cleaned
    # Structure and non-NUL data are preserved.
    assert cleaned["tool_use_id"] == "toolu_1"
    assert cleaned["is_error"] is False
    assert cleaned["content"].startswith("�PNG")  # U+FFFD kept, NUL gone
    assert cleaned["nested"][0] == {"key": "val"}
    assert cleaned["nested"][1:] == ["plain", 7]


def test_strip_nul_json_reproduces_incident_payload() -> None:
    # The exact prod shape: a tool_result whose content inlined a PNG's bytes.
    payload = {
        "tool_use_id": "toolu_017QkVCD9EVY1cpaNahaHGmG",
        "content": "�PNG\r\n" + _NUL + "\rIHDR" + _NUL,
        "is_error": False,
    }
    cleaned = _strip_nul_json(payload)
    assert not _has_nul(cleaned)


def test_strip_nul_json_clean_list_unchanged() -> None:
    attachments = [{"name": "a.png", "mime_type": "image/png"}]
    assert _strip_nul_json(attachments) == attachments
