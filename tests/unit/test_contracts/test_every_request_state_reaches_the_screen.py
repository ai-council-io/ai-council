"""Every state a person's review request can be in has a decision on the screen (ADR-184).

`ReviewRequestView.state` travels to the browser as the lower-cased NAME of
`ReviewRequestState` (`api_gateway/routes/review_activity.py::_request_state`, read off the
generated enum). The review panel decides what each means for the reader in ONE table,
`REQUEST_SHOWN` in `ui/src/features/review/lib/review-request.ts`: a request still waiting says
the review starts by itself, a refused one says why, an expired one says it waited a day.

A state added to the proto tomorrow renders as nothing until somebody decides it — a request the
page cannot describe is not claimed — and the only moment anyone will think about it is the moment
this gate goes red. Derived from the proto's TEXT, never from a list here (a list in this file would
be written by whoever forgot the TypeScript), the way the refusal and run-state gates beside it are.

**What this gate does NOT do:** check that a state renders the right words. The component tests
(`RunReviewControl.activity.test.tsx`) drive each through the panel.
"""

from __future__ import annotations

import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
_PROTO = _ROOT / "proto" / "ai_council" / "review" / "v1" / "review.proto"
_TABLE = _ROOT / "ui" / "src" / "features" / "review" / "lib" / "review-request.ts"
_PANEL = _ROOT / "ui" / "src" / "features" / "review" / "components" / "RunReviewControl.tsx"

_PREFIX = "REVIEW_REQUEST_STATE_"
#: proto3's zero — an unset field. The gateway never sends it as a state a request is in.
_UNSET = f"{_PREFIX}UNSPECIFIED"


def _proto_states() -> set[str]:
    body = _PROTO.read_text(encoding="utf-8")
    block = re.search(r"enum ReviewRequestState \{(.*?)\n\}", body, re.DOTALL)
    assert block is not None, "the enum this gate is about is not in the proto"
    members = set(re.findall(rf"^\s*({_PREFIX}\w+)\s*=", block.group(1), re.M))
    # Five today. The floor proves the regex matched at all: an empty set would satisfy every
    # assertion below without reading anything.
    assert len(members) >= 4, members
    assert _UNSET in members, "the zero member moved; this gate's exclusion is stale"
    return {m.removeprefix(_PREFIX).lower() for m in members - {_UNSET}}


def _table() -> dict[str, str]:
    body = _TABLE.read_text(encoding="utf-8")
    block = re.search(
        r"^export const REQUEST_SHOWN\b[^=]*= \{\n(.*?)^\}", body, re.DOTALL | re.M,
    )
    assert block is not None, f"REQUEST_SHOWN is not declared in {_TABLE.relative_to(_ROOT)}"
    entries = dict(re.findall(r"^\s+(\w+): '([\w-]+)',$", block.group(1), re.M))
    assert len(entries) >= 3, (
        f"this gate reads REQUEST_SHOWN by line shape and found {entries} — if the shape "
        "moved, every assertion built on it is vacuous"
    )
    return entries


def test_every_state_the_wire_carries_is_decided() -> None:
    missing = _proto_states() - set(_table())
    assert not missing, (
        f"the proto can say a request is {sorted(missing)} and REQUEST_SHOWN has no decision "
        "for it — the panel would show nothing about a request a person made"
    )


def test_the_page_decides_nothing_the_wire_cannot_carry() -> None:
    invented = set(_table()) - _proto_states()
    assert not invented, (
        f"REQUEST_SHOWN names {sorted(invented)}, which ReviewRequestState does not have — a "
        "branch no answer can reach, or a misspelling of one that can"
    )


def test_the_panel_consults_the_table_rather_than_a_copy() -> None:
    """The renderer reads REQUEST_SHOWN; a second set of state names there would drift."""
    panel = _PANEL.read_text(encoding="utf-8")
    assert "REQUEST_SHOWN[" in panel
    spelled = {state for state in _proto_states() if f"'{state}'" in panel}
    assert not spelled, (
        f"RunReviewControl.tsx spells the request states {sorted(spelled)} itself — decide them "
        "in REQUEST_SHOWN, and branch on its answer"
    )
