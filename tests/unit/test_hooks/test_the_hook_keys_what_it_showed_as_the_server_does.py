"""The hooks name what they showed exactly as graph-service matches it (KC-0.1).

The hooks carry no copy of the product's packages, so the hook program restates
`ai_council_shared.knowledge_redelivery` — its key (`council-hooks/src/delivery_key.rs`, recorded by
`council-hooks knowledge-read`) and its two numbers (`council-hooks/src/render.rs`).
A copy that drifts fails silently and in the healthy-looking direction: the reader's `held` list
matches nothing, every entry is sent again, and nothing anywhere says so. So the copies are held to
the original by execution, not by reading — the gate the hand-maintained-registry rule asks for
when a copy cannot be avoided.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from ai_council_shared import knowledge_redelivery as shared

from tests.council_hooks_program import held_after_read

REPO = Path(__file__).resolve().parents[3]

_CORPUS = [
    ("3f2a91c4-5b7e-4d18-9a02-6c1e8f4b3d7a::knowledge/decision/b475856c86ed4cb6b8e9bf435a947a96",
     "a" * 64),
    ("3f2a91c4-5b7e-4d18-9a02-6c1e8f4b3d7a::knowledge/note/hook-output-signal-not-noise", ""),
    ("a1000000-0000-4000-8000-000000000001::knowledge/changelog/2026-06-04-сага-ошибок", "b" * 64),
    ("", ""),
]


def _entry(fqn: str, version: str) -> str:
    return f'<knowledge_entry fqn="{fqn}" content_hash="{version}"><content>a</content></knowledge_entry>'


@pytest.mark.parametrize(("fqn", "version"), _CORPUS)
def test_the_hook_s_key_is_the_server_s(fqn: str, version: str) -> None:
    """Executed: the program's hook records the entry under its key, and the key is the shared module's.
    An entry with no version, or no fqn, is held by nobody — on both sides."""
    held = held_after_read("get_knowledge", _entry(fqn, version))
    expected = [(fqn, shared.delivery_key(fqn, version))] if fqn and version else []
    assert held == expected


def test_the_hook_s_numbers_are_the_server_s() -> None:
    """Read off the program's source: it has no command that prints them."""
    render = (REPO / "council-hooks" / "src" / "render.rs").read_text(encoding="utf-8")
    items = re.search(r"pub const HELD_MAX_ITEMS: usize = (\d+);", render)
    minutes = re.search(r"pub const HELD_MAX_MINUTES: i64 = (\d+);", render)
    assert items and minutes, "render.rs no longer names the two numbers where this test reads them"
    assert int(items[1]) == shared.HELD_MAX_ITEMS
    assert int(minutes[1]) == shared.REDELIVERY_WINDOW_MAX_MINUTES
