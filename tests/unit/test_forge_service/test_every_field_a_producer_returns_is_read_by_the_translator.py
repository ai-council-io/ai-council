"""The field list comes from the dataclass, never from whoever wrote this file.

`ForgeServicer` translates adapter dataclasses into proto messages. A field the
dataclass grows and the translator never mentions is dropped at that hop — no
error, no warning, no failing test. This repository has lost four fields exactly
that way (`deleted_at`, `deleted`, `branches`, `has_more`).

## Why the obvious gate does not work, measured on this file's own predecessors

Two hop tests already existed here, and both were written by the author of the
change they guard::

    test_the_triplet_and_both_absences_survive_the_servicer   asserts 4 named fields
    test_the_published_note_survives_the_servicer             asserts 3 of 5

Both run the REAL producer and the REAL translator, which is better than a
hand-built fixture — and neither can see a FIFTH field, because the list of
fields to compare is typed out by hand. The person who forgets to carry a new
field is the same person who forgets to add it to the list, so the list forgets
identically. That is the registry trap
(`correctness-must-not-depend-on-a-hand-maintained-registry`) applied to an
assertion instead of to a lookup table.

Measured before writing this: dropping `created_at` from `_note_to_proto` DOES
redden the suite — but through `test_servicer.py::TestListMRNotes`, on the
READING path, because the translator happens to be shared. Luck, not design. A
field carried only by the publication path would have gone through untouched.

## What this checks, and what it deliberately does not

It derives the population from `dataclasses.fields(...)` and asserts each field
is READ by the translator's source. That catches the defect that actually
happens — a field added to the dataclass and never mentioned at the seam — and
it is blind to a field mentioned but mis-mapped (`head_sha=mr.merge_commit_sha`).
The value-level hop tests beside it cover that direction; this one covers the
direction they structurally cannot.

Both halves are needed and neither subsumes the other, which is why this is a
separate file rather than more assertions in the existing ones.

## The exemption list is a list of REASONS, not of names

A field that must not cross is a decision (rule 4 of
`a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader`), and
an undocumented omission is indistinguishable from an oversight. So an exempt
field needs a sentence here, and a NEW field with no sentence fails the build
until somebody writes one.
"""

from __future__ import annotations

import ast
import dataclasses

import pytest
from forge_service import servicer as servicer_module
from forge_service.adapter import (
    Branch,
    Commit,
    DiffRefs,
    ForgeBranchProtection,
    MergeRequest,
    MergeRequestNote,
    Participant,
    PushCredential,
    Repo,
)

from tests.source_reading import attribute_names, attributes_read, source_of

#: Producer dataclass -> the translator that puts it on the wire. This pairing IS
#: the seam and cannot be computed; what IS derived — and where the defect lives
#: — is each one's FIELD LIST.
_SEAMS: list[tuple[type, str]] = [
    (MergeRequest, "_mr_to_proto"),
    (MergeRequestNote, "_note_to_proto"),
    (DiffRefs, "_mr_to_proto"),
    (Participant, "_participant_to_proto"),
    (Repo, "_repo_to_proto"),
    (Branch, "_branch_to_proto"),
    (Commit, "_commit_to_proto"),
    (PushCredential, "_push_credential_to_proto"),
    (ForgeBranchProtection, "_branch_protection_to_proto"),
]

#: (dataclass name, field) -> why it deliberately does not cross this seam.
#: Kept so every genuine omission is written down rather than quietly appended to
#: a skip list.
_DELIBERATELY_NOT_CARRIED: dict[tuple[str, str], str] = {
    ("MergeRequest", "fork_line"): (
        "an input of the derived `line`, which crosses as `line` (ADR-213): every reader "
        "asks which line reviews the merge request, never how it was named, and a second "
        "field would be a second answer to that question"
    ),
}


def _attributes_read(func_name: str) -> set[str]:
    """The shared seam walk, bound to this module's servicer.

    The WALK lives in `tests/source_reading.py::attributes_read` — one
    implementation for every gate of this shape. It got there because a peer and
    I wrote it independently three minutes apart and the two copies had already
    diverged (one recursive with a depth parameter, one inlined at a single
    frame): identical at depth 1, silently different the day somebody needs two.
    That is the drift `one rule per idea, in one place` names.

    What stays LOCAL is the seam map below: which dataclass crosses at which
    translator is a fact about THIS service, and two gates deriving from two
    different producers is legitimate. The machinery duplicated; the rule did
    not.
    """
    return attributes_read(getattr(servicer_module, func_name))


def test_the_seam_map_is_not_empty_and_names_real_translators() -> None:
    """The floor, because an empty parametrize is a SKIP rather than a failure.

    A typo in a translator name would otherwise make its whole dataclass
    invisible to this gate while the run still reported success.
    """
    assert len(_SEAMS) >= 6, f"the seam map collapsed to {_SEAMS}"
    for producer, func_name in _SEAMS:
        assert dataclasses.is_dataclass(producer), producer
        assert hasattr(servicer_module, func_name), (
            f"{func_name} does not exist in the servicer — the seam map names a "
            f"translator that was renamed or removed"
        )


@pytest.mark.parametrize(
    ("producer", "translator"),
    _SEAMS,
    ids=[f"{p.__name__}-{f}" for p, f in _SEAMS],
)
def test_every_field_of_the_producer_is_read_at_the_seam(
    producer: type, translator: str,
) -> None:
    """The population is `dataclasses.fields`, so a new field is covered by birth.

    That is the whole point: nobody has to remember to extend a list. Add a field
    to `MergeRequest` and forget it in `_mr_to_proto`, and this fails naming the
    field — before the value reaches a reader who cannot tell "absent" from
    "empty".
    """
    read = _attributes_read(translator)
    missing = [
        f.name
        for f in dataclasses.fields(producer)
        if f.name not in read
        and (producer.__name__, f.name) not in _DELIBERATELY_NOT_CARRIED
    ]

    assert not missing, (
        f"{producer.__name__} carries {missing} and {translator} never reads "
        f"them, so they die at the gRPC seam in silence. Either carry them, or "
        f"add each to _DELIBERATELY_NOT_CARRIED with the reason it must not "
        f"cross — an undocumented omission cannot be told from an oversight."
    )


def test_the_scan_finds_a_field_it_is_supposed_to_find() -> None:
    """The positive control, planted deliberately rather than landing by luck.

    A scan returning an empty set would pass the test above only if every
    dataclass were empty too — but a scan returning EVERYTHING (walking the
    wrong tree, say) would pass it always. This is the row whose answer is known
    before the run, in both directions.
    """
    read = _attributes_read("_mr_to_proto")

    assert "head_sha" in read
    assert "diff_refs" in read
    assert "absent_because" in read, (
        "the nested DiffRefs construction is not being walked, so every field of "
        "the nested message is invisible to this gate"
    )
    assert "provider_note_id" not in read, (
        "the scan reaches beyond its seam — `_note_to_proto` is not called by "
        "`_mr_to_proto`, so a scan that sees its fields is reading the whole "
        "module and would report every field as carried, everywhere"
    )


def test_the_scan_follows_delegation_one_frame_down() -> None:
    """The other end of the definition, and the one that was measured wrong.

    Before the widening, moving a nested construction into a helper — a refactor
    with no behaviour change — made the gate report four dropped fields. Pinned
    here so it cannot be quietly reverted, and pinned on a translator that
    ACTUALLY delegates today, so the assertion is not vacuous.
    """
    delegating = [
        name for _, name in _SEAMS
        if attribute_names(ast.parse(source_of(getattr(servicer_module, name))))
        != _attributes_read(name)
    ]

    assert delegating, (
        "no translator's helper adds anything today, so this assertion proves "
        "nothing about delegation right now — it is kept because the FIRST one "
        "to delegate must not turn the gate red on correct code"
    )
    for name in delegating:
        own = attribute_names(
            ast.parse(source_of(getattr(servicer_module, name))),
        )
        assert _attributes_read(name) > own


def test_an_exemption_without_a_reason_cannot_be_added() -> None:
    """The exemption list is REASONS, and this is what keeps it that way.

    Without it a future author closes a failure by adding a name with an empty
    string, which reads as a decision and is an oversight wearing its clothes.
    """
    for key, reason in _DELIBERATELY_NOT_CARRIED.items():
        assert len(reason.split()) >= 5, (
            f"{key} is exempted with {reason!r} — an exemption is a decision and "
            f"has to say what it is"
        )


def test_a_producer_missing_from_the_map_is_visible() -> None:
    """The blind spot, named where it is read.

    This gate checks the seams it is told about, so a dataclass whose translator
    nobody added here is invisible to it. The population is therefore asserted
    against the adapter's own dataclasses: a new one fails until it is either
    mapped or explained.
    """
    from forge_service import adapter as adapter_module  # noqa: PLC0415

    exported = {
        name
        for name, obj in vars(adapter_module).items()
        if dataclasses.is_dataclass(obj) and not name.startswith("_")
    }
    mapped = {p.__name__ for p, _ in _SEAMS}
    #: `PushToken` is the provider-neutral half of a push credential and never
    #: crosses on its own — the adapter wraps it in `PushCredential`, which is
    #: mapped above. `LinePosition` travels the other way (ADR-162): the servicer
    #: BUILDS it from `CreateMRLineCommentRequest`, and no answer carries one back,
    #: so there is no seam onto the wire for it to lose a field at.
    unmapped = exported - mapped - {"PushToken", "LinePosition"}

    assert not unmapped, (
        f"{sorted(unmapped)} are adapter dataclasses with no seam in the map. "
        f"Either they never cross to proto — say so here — or they cross "
        f"unwatched, which is the case this file exists for."
    )
