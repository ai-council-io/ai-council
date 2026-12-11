"""How a knowledge entry is spelled on its graph node.

`_build_knowledge_props` builds the whole node of a new entry — every writer of an entry takes its
map from here, and `test_every_body_write_states_its_length.py` holds them to it. `BODY_SET` and
`body_params` are what a write of an entry's body sets beside the body: its length and the
requirement numbers it names. The writers live in `graph_service.domain.knowledge.entries`,
`merge`, `imports` and `revalidation`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from ai_council_shared.content_hash import knowledge_content_hash

from graph_service.diagram_validation import STATE_VALID
from graph_service.domain.entry_requirements import requirement_props
from graph_service.domain.knowledge.rows import tags_json
from graph_service.domain.provenance import provenance_props

#: What a write of an entry's body sets beside it, the entry bound to `k`: what is read instead of the body — its
#: length (KR-49) and the requirement numbers it names with the rule that read them (KR-51). `body_params` gives the
#: values; every writer of a body stores all of them (`test_every_body_write_states_its_length.py`).
BODY_SET = (
    "k.content = $content, k.content_chars = $content_chars, "
    "k.requirements_named = $requirements_named, k.requirements_named_rule = $requirements_named_rule"
)


def body_params(content: str) -> dict[str, Any]:
    """The values `BODY_SET` writes for ``content``: the length as one review measures it (`len`) and the numbers
    from `entry_requirements.requirement_props`."""
    return {"content": content, "content_chars": len(content), **requirement_props(content)}


def _build_knowledge_props(
    entry_type: str,
    title: str,
    content: str,
    fmt: str,
    tags: list[str] | None,
    affected_patterns: list[str] | None,
    project_id: str,
    now: str,
    *,
    author_ids: list[str] | None = None,
    is_draft: bool = False,
    draft_owner_id: str = "",
    validation_state: str = STATE_VALID,
    provenance_source: str = "session",
    cited_files: Sequence[str] | None = None,
    work_ref: str = "",
    applies_when: str = "",
) -> dict[str, Any]:
    props: dict[str, Any] = {
        "type": entry_type,
        "title": title,
        # The body and what is read instead of it — its length (KR-49), the requirement numbers it names (KR-51):
        # every write of `content` writes them beside it (`body_params`).
        **body_params(content),
        "format": fmt,
        # How the body was looked at, not what it says — deliberately absent from
        # ``knowledge_content_hash`` below, so stamping it never churns the hash.
        "validation_state": validation_state,
        "tags": tags_json(tags or []),
        "affected_patterns": json.dumps(affected_patterns or []),
        "author_ids": json.dumps(author_ids or []),
        "project_id": project_id,
        "created_at": now,
        # A TEMPORAL, not the ISO string `created_at` carries — and the asymmetry is the
        # point. `updated_at` is what four ORDER BY clauses sort on, and Neo4j orders type
        # GROUPS before values: while half this property was a string and half a datetime,
        # every string-typed entry outranked every datetime-typed one whatever instant it
        # named. Measured 2026-09-08 on ai-council: 48 % of files with >=10 candidates got a
        # top-10 that was not the ten most recent, worst case 3 of 10.
        #
        # The driver encodes a `datetime` as a Neo4j DateTime, so the one thing a caller
        # cannot do here is hand over a string. `created_at` stays ISO because it is
        # uniformly ISO on all 3 923 live nodes and therefore orders correctly as it is;
        # converting it is a separate change with its own migration. The split is pinned by
        # tests/unit/test_graph_service/test_one_timestamp_property_cannot_carry_two_types.py
        "updated_at": datetime.now(UTC),
        # AM-10.1: where the claim came from, as data rather than prose. Like
        # `validation_state` this describes HOW the entry came to be, not what it says, so
        # it stays out of `knowledge_content_hash` — recording provenance must not churn
        # the identity of an unchanged entry.
        **provenance_props(provenance_source, cited_files or [], work_ref),
        # AM-11.4: only a procedure has one, so the property stays absent elsewhere rather
        # than adding an empty string to 800 entries.
        **({"applies_when": applies_when.strip()} if applies_when.strip() else {}),
        # Second identity key next to the FQN: import and dedup decisions ask
        # "same entry, or same entry CHANGED?", which the FQN alone cannot
        # answer (a knowledge FQN is a random UUID — the title is not a key at
        # all).  Every writer must keep this in step with the body; the
        # invariant is pinned by test_content_hash_invariant.py.
        "content_hash": knowledge_content_hash(
            entry_type=entry_type,
            title=title,
            content=content,
            fmt=fmt,
            tags=tags,
            affected_patterns=affected_patterns,
        ),
    }
    if is_draft:
        props["is_draft"] = "true"
        props["draft_owner_id"] = draft_owner_id
    return props
