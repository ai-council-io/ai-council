"""A Latin abbreviation in prose is not a module path.

`infer_patterns_from_text` guesses anchors for an entry whose author gave none, and it reads a
dotted lowercase run as a module path. "i.e." and "e.g." are dotted lowercase runs. Reported by a
ticket-distillation job on 2026-09-16 (Admin → System Health → Agent impediments): the store had
guessed the anchor `.*i\\.e.*` from the body of a Redmine ticket note, and the agent had to clear it
by hand. Reproduced one to one on 2026-09-28.

Such an anchor is not merely dead. `.*e\\.g.*` matches any FQN carrying `e.g` — `package.gradle`,
`service.go` — so the entry would be delivered beside files it never mentions.

The control is the shape the inference exists for: a real dotted path and a real file name must
still become anchors, or the fix would have bought silence by switching the guess off.
"""

from __future__ import annotations

import pytest
from ai_council_shared.pattern_inference import infer_patterns_from_text


def _anchors(body: str) -> list[str]:
    return [p.replace("\\", "") for p in infer_patterns_from_text("Ticket #10844: reinit", body)]


@pytest.mark.parametrize(
    "body",
    [
        "The reinit step, i.e. the shop re-init, runs nightly.",
        "Use a stable key, e.g. the terminal name.",
        "The pipeline (a.k.a. the nightly sync) reads the terminal name.",
        "Several fields (i.e., e.g., and so on) are optional.",
    ],
)
def test_an_abbreviation_becomes_no_anchor(body: str) -> None:
    assert _anchors(body) == [], _anchors(body)


def test_code_named_beside_an_abbreviation_still_does() -> None:
    """The control: the guess keeps working for what it was built to find."""
    anchors = _anchors(
        "The reinit, i.e. graph_service.domain.knowledge.rebind, reads common/shop_reinit.py "
        "(e.g. on every nightly run).",
    )
    assert ".*graph_service.domain.knowledge.rebind.*" in anchors
    assert ".*shop_reinit.py.*" in anchors
    assert not any(a in (".*i.e.*", ".*e.g.*") for a in anchors), anchors
