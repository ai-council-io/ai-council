"""Does a stored judgement still apply to THIS finding? (ADR-040, block B5)

A finding has two identities, exactly as a review unit does, and one alone is
wrong in each direction::

    identity     the FQN, content-free    survives an edit above it in the file
    fingerprint  WITH content             decides whether a stored verdict applies

Built for ALL THREE source kinds at once rather than for the one asking. Review
is the first CONSUMER that cannot work without it — publication needs to know
whether a comment it already posted is about the same finding — but the mechanism
belongs to the finding domain, not to review.

Two of the three inputs already existed and were simply never read::

    native     the smell's FQN is derived from content — already a content key
    external   SonarQube ships a per-line `hash`, and nothing consumed it
    model      nothing arrives; the quoted fragment IS the content

**The external case carries a measurement, not a guess** (this deployment,
2026-09-01, 4709 external findings)::

    located, hash present   4706
    located, NO hash           3   file-level rules (php:S113) — no line, no line hash
    line present, no hash      0   the only position-dependent cell, and it is EMPTY

A file-level finding is therefore not an incomplete one: its content is the rule
and the file, and it is perfectly stable. A finding that HAS a line and no hash is
the shape that could only be matched by POSITION — nonexistent today, and refused
rather than signed, because a verdict that follows a line rather than a defect is
worse than no verdict.

**The line number never enters a fingerprint.** An edit above a finding moves its
line and leaves the finding alone.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

#: Separator for hashed parts: a byte no input can contain, so two different
#: tuples of parts cannot flatten into one string.
_SEP: Final = "\x1f"


class SourceKind(StrEnum):
    """Who produced the finding. Part of the fingerprint.

    A model finding and an analyzer finding that happen to share a rule name are
    not the same finding, and their verdicts are not interchangeable.
    """

    NATIVE = "native"
    EXTERNAL = "external"
    MODEL = "model"


@dataclass(frozen=True)
class FindingFingerprint:
    """Resolved (``value``) or refused (``unusable_reason``). Never both.

    The refusal exists because the two-state version fails in the direction
    nobody notices: hashing an unknown input as an empty string makes two
    DIFFERENT unknowns produce one digest, and a digest that matches reads as
    "already judged".
    """

    value: str = ""
    unusable_reason: str = ""


def finding_fingerprint(
    *,
    kind: SourceKind,
    rule: str,
    file_path: str = "",
    line_hash: str = "",
    line: int | None = None,
    content_fqn: str = "",
    fragment: str = "",
) -> FindingFingerprint:
    """Whether a stored judgement about this finding still applies.

    Each kind supplies its own content evidence; the checks below name which one
    is missing, because a caller told only "unusable" must re-judge, while one
    told WHY can fix the cause.
    """
    missing = _first_unresolved(
        kind=kind, rule=rule, file_path=file_path, line_hash=line_hash,
        line=line, content_fqn=content_fqn, fragment=fragment,
    )
    if missing:
        return FindingFingerprint(unusable_reason=missing)

    # Each kind contributes ITS OWN evidence rather than a fixed tuple with empty
    # slots. With padding the field POSITIONS separated the kinds by accident, so
    # the kind itself carried nothing and could be dropped with no observable
    # effect — a mutation proved exactly that. Here two kinds whose evidence reads
    # the same collide unless the kind is hashed in, which is what makes it
    # load-bearing rather than decorative.
    #
    # `line` is deliberately absent: an edit above the finding moves it and
    # changes nothing about the finding.
    parts = (kind.value, rule, *_evidence(
        kind=kind, file_path=file_path, line_hash=line_hash,
        content_fqn=content_fqn, fragment=fragment))
    return FindingFingerprint(
        value=hashlib.sha256(_SEP.join(parts).encode()).hexdigest())


def _evidence(
    *, kind: SourceKind, file_path: str, line_hash: str,
    content_fqn: str, fragment: str,
) -> tuple[str, ...]:
    """The content THIS kind signs with. Total over the kinds."""
    if kind is SourceKind.NATIVE:
        return (content_fqn,)
    if kind is SourceKind.MODEL:
        return (fragment,)
    return (file_path, line_hash)


def _first_unresolved(
    *,
    kind: SourceKind,
    rule: str,
    file_path: str,
    line_hash: str,
    line: int | None,
    content_fqn: str,
    fragment: str,
) -> str:
    """The first input this kind needs and does not have, phrased for a person."""
    if not rule.strip():
        return "the finding names no rule, so two different findings would sign alike"
    if kind is SourceKind.NATIVE:
        if not content_fqn.strip():
            return (
                "a native finding signs with its content-derived fqn, and none was given"
            )
        return ""
    if kind is SourceKind.MODEL:
        if not fragment.strip():
            return (
                "a model finding signs with the fragment it quoted, and none was given"
            )
        return ""
    # EXTERNAL. Measured: a file-level finding legitimately has neither line nor
    # line hash, and is stable — its content is the rule and the file. A finding
    # that HAS a line and no hash could only be matched by position, so it is
    # refused rather than signed.
    if not file_path.strip():
        return "an external finding signs with its file, and none was given"
    if not line_hash.strip() and line is not None:
        return (
            "the finding names a line but no line hash, so it could only be matched "
            "by position — and an edit above it moves that position"
        )
    return ""
