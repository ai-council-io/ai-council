"""Every field of the state-service ``Project`` is declared at the gateway, or classified.

This hop has now eaten FIVE fields. Four are recorded in
`test_degraded_survives_the_gateway.py` and
`test_knowledge_list_envelope_survives_the_gateway.py` — `deleted_at`, `deleted`,
`branches` (which crossed four services and died three separate times) and
`has_more`. The fifth was `company_id`, measured 2026-09-02: state-service sets
it, the proto documents it, and `ProjectResponse` did not name it, so pydantic
removed it in silence.

`owner_id` is the control that makes the fifth a finding rather than a policy:
the gateway declares it, so the hop was not cutting ownership fields as a class
— it dropped exactly one.

## Why the population is the PROTO, not a list of expected keys

A test that enumerates the keys is written by the same person who forgot one, so
it forgets the same key. `dataclasses.fields(Project)` is the producer's own
declaration: a field added to the proto next year is in this gate's population
without anybody remembering this file.

## Why THREE buckets and not an exempt-list

The convention says a field that must not cross is a DECISION and gets a comment
saying so. Folding every non-crossing field into one "exempt" list would make a
decision and an oversight look identical again — which is the defect this gate
exists to catch, re-created inside the gate.

    RENAMED      crosses under another name; the gate checks the target exists
    WITHHELD     a decision, with the reason it is not sent
    UNEXPLAINED  measured as not crossing; nobody has said why

`UNEXPLAINED` is not a synonym for allowed. It holds the line — no NEW silent
omission can appear — while refusing to launder three fields nobody has ruled on
into three that somebody approved. Moving one to `WITHHELD` requires writing the
reason; moving it to the schema requires one line in the mapper.

## What this gate cannot see

That a declared field carries the RIGHT value. `head_sha=mr.merge_commit_sha` is
the recorded instance of that class, one service over. Declaration is necessary
and not sufficient; the value tests beside this one carry the other half.
"""

from __future__ import annotations

import dataclasses

import pytest
from ai_council_proto.ai_council.state.v1 import Project
from api_gateway.schemas.projects import ProjectResponse

#: Proto field -> the schema field it arrives as. The gate asserts the target is
#: really declared, so a rename cannot hide a drop.
RENAMED: dict[str, str] = {
    "path": "repository_url",
    "settings_json": "settings",
}

#: Proto field -> why the gateway deliberately does not send it.
WITHHELD: dict[str, str] = {
    "local_clone_path": (
        "a path inside Council's own container, meaningless to any client and "
        "an infrastructure detail the thin proxy has no reason to publish"
    ),
}

#: Proto field -> what was MEASURED, not why it is right. Nobody has ruled on
#: these; the entry records that, so the next reader knows the difference
#: between a field somebody decided about and a field somebody missed.
UNEXPLAINED: dict[str, str] = {
    "created_at": "not surfaced today; no consumer was found asking for it",
    "updated_at": "not surfaced today; no consumer was found asking for it",
}

#: A floor against a walk that resolved nothing. A gate whose population comes
#: back empty certifies every field it cannot see.
_MIN_PROTO_FIELDS = 12


def _proto_fields() -> set[str]:
    return {f.name for f in dataclasses.fields(Project)}


def test_the_walk_finds_a_population() -> None:
    """A broken walk passes every assertion below."""
    fields = _proto_fields()
    assert len(fields) >= _MIN_PROTO_FIELDS, (
        f"only {len(fields)} fields found on the Project message — the walk is "
        "broken, and a broken walk cannot notice a dropped field."
    )


def test_the_gate_can_see_a_declared_field() -> None:
    """The positive control, and the field this gate was written for.

    Without it every assertion below would pass on a gate that reads the schema
    as empty and calls everything undeclared — or as everything and calls
    nothing missing.
    """
    declared = set(ProjectResponse.model_fields)
    assert "company_id" in declared, (
        "company_id is not declared on ProjectResponse. state-service sets it "
        "and the proto documents it; undeclared, pydantic drops it with no "
        "error and no failing test — a listing that legitimately spans several "
        "companies then hands its reader no way to tell them apart."
    )
    assert "owner_id" in declared, (
        "owner_id is the control that shows this hop does not cut ownership "
        "fields as a class — without it, a company_id drop reads as policy."
    )


@pytest.mark.parametrize("field", sorted(_proto_fields()))
def test_the_field_is_declared_or_classified(field: str) -> None:
    """Every proto field either reaches the reader or is written down."""
    declared = set(ProjectResponse.model_fields)
    if field in declared:
        return
    if field in RENAMED:
        target = RENAMED[field]
        assert target in declared, (
            f"{field} is classified as arriving under the name {target!r}, and "
            f"{target!r} is not declared on ProjectResponse — so the rename is "
            "hiding a drop, which is the shape this gate exists to catch."
        )
        return
    if field in WITHHELD or field in UNEXPLAINED:
        return

    pytest.fail(
        f"Project.{field} is produced by state-service and is declared nowhere "
        "on ProjectResponse, so pydantic removes it silently — no error, no "
        "warning, no failing test. Declare it in the schema AND the mapper, or "
        "classify it: RENAMED if it crosses under another name, WITHHELD with "
        "the reason it must not cross, UNEXPLAINED if you are only recording "
        "that it does not."
    )


def test_a_classification_names_a_real_field() -> None:
    """A classification for a field that no longer exists is a stale excuse.

    Left in place it would keep covering nothing while looking like coverage,
    and would silently cover a NEW field that happened to reuse the name.
    """
    fields = _proto_fields()
    stale = sorted(
        (RENAMED.keys() | WITHHELD.keys() | UNEXPLAINED.keys()) - fields,
    )
    assert not stale, (
        f"{stale} are classified here and are not fields of Project any more. "
        "Delete the entries — a classification outlives the field it excuses."
    )


def test_a_classification_is_in_exactly_one_bucket() -> None:
    """Two answers for one field is the ambiguity this gate is written against."""
    keys = list(RENAMED) + list(WITHHELD) + list(UNEXPLAINED)
    duplicated = sorted({k for k in keys if keys.count(k) > 1})
    assert not duplicated, (
        f"{duplicated} appear in more than one bucket, so the file gives two "
        "answers to 'why does this not cross' and a reader cannot tell which."
    )


def test_a_withheld_field_carries_a_reason_rather_than_a_name() -> None:
    """A decision with no reason is indistinguishable from an oversight.

    That sentence is the convention's own, and it is why WITHHELD is checked
    while UNEXPLAINED is not: an UNEXPLAINED entry does not claim to be a
    reason, so holding it to one would only invite an invented rationale.
    """
    thin = sorted(k for k, why in WITHHELD.items() if len(why.split()) < 5)
    assert not thin, (
        f"{thin} are withheld with no reason worth the name. Say why the field "
        "must not cross — 'not needed' is what an oversight looks like."
    )
