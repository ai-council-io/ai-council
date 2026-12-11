"""A writer's tree reading is read as the hook program's `knowledge-tree` sends it, and nothing else is taken
(R-KR-55).

The hook is the only producer; a reading it could not have sent — a state only the sweep writes, a
dirty list that is not a list of paths, more paths than the hook's ceiling — is refused with its
cause rather than stored as a measurement.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.uncommitted import MAX_DIRTY_PATHS, TreeState

pytestmark = pytest.mark.requirement("R-KR-55")


@pytest.mark.parametrize("payload", [
    {"state": "landed"},
    {"state": "overdue"},
    {"state": ""},
    {"state": "read", "dirty": "a.py"},
    {"state": "read", "dirty": [1]},
    {"state": "read", "dirty": ["a"] * (MAX_DIRTY_PATHS + 1)},
    {"state": "read", "fingerprints": ["a.py"]},
    {"state": "read", "fingerprints": {"a.py": "not-a-fingerprint"}},
    {"state": "read", "fingerprints": {"a.py": None}},
])
def test_a_reading_the_hook_could_not_have_sent_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"state|dirty|fingerprints"):
        TreeState.from_payload(payload)


def test_a_reading_is_read_as_the_hook_sends_it() -> None:
    tree = TreeState.from_payload({
        "state": "read", "head": "abc", "root": "/x/", "dirty": ["/a.py", "a.py", "b/"], "truncated": True,
        "fingerprints": {"/a.py": "0123456789abcdef0123456789abcdef", "b/": ""},
    })
    assert tree == TreeState(
        state="read", head="abc", root="/x", dirty=("a.py", "b"), truncated=True,
        fingerprints={"a.py": "0123456789abcdef0123456789abcdef", "b": ""},
    )


def test_truncated_is_read_only_when_it_is_true() -> None:
    """A text carrier's "false" is truthy; the hook sends a JSON boolean and only `true` counts."""
    assert TreeState.from_payload({"state": "read", "truncated": "false"}).truncated is False
