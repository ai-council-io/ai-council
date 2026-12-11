"""Every relation row the producer gives words to reaches the reader with them (KR-41).

graph-service's `claim_delivery.claim_payload` puts `wording` on every row of every relation a
position stands in. Until KR-41 only the dispute rows were printed with theirs: a supersession's words
were neither written nor shown, and the reader of a replaced entry learned only that it was replaced.

The population is read off the producer, not listed here (`Correctness must not depend on a
hand-maintained registry`): the payload keys whose rows carry `wording`, from a real `claim_payload`
of a position standing in every relation at once. Each renderer that prints a claim's marks — the MCP
marks and the MCP `<review>` block, and their twin in the Read hook — must print each such row's words.
The UI renders the same payload in TypeScript; its own test holds it
(`ui/src/features/knowledge/components/ReviewMarks.test.tsx`), and
`test_the_knowledge_page_declares_every_review_key_the_agent_reads.py` holds its types to this payload.

WHAT TURNS IT RED: a renderer that drops the words of one relation's rows; a new relation whose rows
carry words and no renderer prints them.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from graph_service.domain.claim_delivery import claim_payload
from graph_service.domain.claims import ReaderClaim, Relation, label_for, stored_claim
from mcp_server.hook_delivery import file_context
from mcp_server.tools.formatters import fmt_review, review_marks

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"
PID = "41414141-4141-4141-4141-414141414141"
LINE = f"{PID}::branch/r/main"
METHOD = "python_function/m.f"

pytestmark = pytest.mark.requirement("R-KR-25", "R-KR-31")


def _stored(name: str) -> Any:  # noqa: ANN401
    return stored_claim({
        "fqn": f"{PID}::claim/{name}", "entry_fqn": f"{PID}::knowledge/note/{name}", "kind": "code_description",
        "entry_hash": f"h-{name}", "verified_commit": "c-main1234", "verified_fingerprints": json.dumps({METHOD: "f"}),
        "written_at": "2026-11-01T00:00:00+00:00", "updated_at": "2026-11-02T00:00:00+00:00",
    }, LINE)


def _payload() -> dict[str, Any]:
    """A position in every relation at once, each row with words of its own, through the producer."""
    reader = ReaderClaim(
        f"{PID}::knowledge/note/me", "superseded", _stored("me"), 0,
        superseded_by=(Relation(_stored("newer"), "c-main1234", "words of the row superseding me"),),
        replaces=(Relation(_stored("older"), "c-main1234", "words of the row I supersede"),),
        disputes=(Relation(_stored("rival"), "", "words of the row disputing me"),),
    )
    titles = {
        f"{PID}::knowledge/note/{n}": {"title": f"{n} title", "type": "note"} for n in ("newer", "older", "rival")
    }
    return claim_payload(reader, label_for(reader, {METHOD: "f"}, entry_hash_now="h-me"), titles)


def _worded_rows(payload: dict[str, Any]) -> dict[str, list[str]]:
    """The payload's keys whose rows carry words, and those words — read off what the producer made."""
    return {
        key: [str(row["wording"]) for row in rows]
        for key, rows in payload.items()
        if isinstance(rows, list) and rows and all(isinstance(r, dict) and "wording" in r for r in rows)
    }


def _hook() -> ModuleType:
    """The Read hook's renderer — mcp-server's own since HK-1.2 (`hook_delivery.file_context`)."""
    return file_context


def _renderers() -> dict[str, Any]:
    hook = _hook()
    return {
        "mcp review_marks": lambda claim: "\n".join(review_marks(claim)),
        "mcp fmt_review": lambda claim: "\n".join(fmt_review({"claim": claim})),
        "hook _mark_lines": lambda claim: "\n".join(hook._mark_lines({"claim": claim})),  # noqa: SLF001
    }


def test_the_producer_gives_words_to_every_relation_a_position_stands_in() -> None:
    worded = _worded_rows(_payload())

    assert set(worded) == {"replaced_by", "replaces", "disputes"}, worded
    assert all(all(w) for w in worded.values()), "a row carried the key and no words: the fixture is wrong"


@pytest.mark.parametrize("renderer", sorted(_renderers()))
def test_every_renderer_prints_the_words_of_every_worded_row(renderer: str) -> None:
    payload = _payload()
    rendered = _renderers()[renderer](payload)

    missing = {key: w for key, words in _worded_rows(payload).items() for w in words if w not in rendered}
    assert not missing, f"{renderer} dropped the words of {sorted(missing)}: {rendered}"
