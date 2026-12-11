"""Unit tests for materialising tool_result images into scratch artifacts.

A ``tool_result`` may carry inline images (e.g. a screenshot). The bridge
writes them to the session scratch dir — the existing harvester then uploads
them as inline conversation artifacts at turn end — and strips the heavy
``images`` field so raw base64 never rides the WS frame nor lands in the jsonb
row (the bytes-in-jsonb crash this path replaces).
"""
from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any

from claude_bridge.main import _materialize_tool_result_images

# A 1x1 PNG, base64.
_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _session(scratch: str) -> Any:  # noqa: ANN401 — duck-typed BridgeSession
    return SimpleNamespace(scratch_dir=scratch, log=None)


def _msg(images: list[dict[str, str]], *, tool_use_id: str = "tool_x") -> Any:  # noqa: ANN401
    # Returns Any: the production param is the ServerMessage TypedDict union and
    # pyright rejects a plain dict literal there — the runtime shape is correct.
    return {
        "type": "tool_result",
        "tool_use_id": tool_use_id,
        "content": "[image output]",
        "is_error": False,
        "images": images,
    }


def test_writes_image_to_scratch_and_strips_field(tmp_path: Any) -> None:  # noqa: ANN401
    msg = _msg([{"media_type": "image/png", "data_b64": _PNG_B64}])
    cleaned: Any = _materialize_tool_result_images(_session(str(tmp_path)), msg)
    # The heavy field is gone; the rest of the message survives.
    assert "images" not in cleaned
    assert cleaned["content"] == "[image output]"
    assert cleaned["tool_use_id"] == "tool_x"
    # The image landed in scratch with a .png name (so the harvester re-derives
    # image/png from the filename) and the correct bytes.
    written = list(tmp_path.glob("tool-image-*.png"))
    assert len(written) == 1
    assert written[0].read_bytes() == base64.b64decode(_PNG_B64)


def test_extension_follows_media_type(tmp_path: Any) -> None:  # noqa: ANN401
    msg = _msg([{"media_type": "image/jpeg", "data_b64": _PNG_B64}])
    _materialize_tool_result_images(_session(str(tmp_path)), msg)
    assert list(tmp_path.glob("*.jpg"))


def test_multiple_images_each_written(tmp_path: Any) -> None:  # noqa: ANN401
    msg = _msg([
        {"media_type": "image/png", "data_b64": _PNG_B64},
        {"media_type": "image/png", "data_b64": _PNG_B64},
    ])
    _materialize_tool_result_images(_session(str(tmp_path)), msg)
    assert len(list(tmp_path.glob("tool-image-*.png"))) == 2


def test_invalid_base64_skipped_but_field_stripped(tmp_path: Any) -> None:  # noqa: ANN401
    msg = _msg([{"media_type": "image/png", "data_b64": "not valid base64 !!!"}])
    cleaned: Any = _materialize_tool_result_images(_session(str(tmp_path)), msg)
    assert "images" not in cleaned          # always stripped
    assert not list(tmp_path.iterdir())     # nothing written for a bad image


def test_no_scratch_dir_drops_bytes_but_strips_field() -> None:
    # Workspace mode (scratch disabled): no place to write, so the image is
    # dropped — but the field MUST still be stripped (never reaches WS / row).
    msg = _msg([{"media_type": "image/png", "data_b64": _PNG_B64}])
    cleaned: Any = _materialize_tool_result_images(_session(""), msg)
    assert "images" not in cleaned
    assert cleaned["content"] == "[image output]"


def test_unsafe_tool_use_id_sanitised_in_filename(tmp_path: Any) -> None:  # noqa: ANN401
    msg = _msg(
        [{"media_type": "image/png", "data_b64": _PNG_B64}],
        tool_use_id="../../etc/passwd",
    )
    _materialize_tool_result_images(_session(str(tmp_path)), msg)
    # No path traversal: every written file stays directly under scratch.
    written = list(tmp_path.glob("tool-image-*.png"))
    assert len(written) == 1
    assert written[0].parent == tmp_path
