"""Whether a finding can hang on its line of the merge request, and why not (ADR-162).

**What it does NOT do, first:** it does not place a finding on a line the change did
not ADD. GitLab anchors a comment on an unchanged line by its old-side number as well,
and the review keeps only the new side (`domain/anchoring.py` locates the quote on the
new side; `Hunk` carries no old start). Such a finding goes in the general note, with
this reason beside it. Nor does it know whether the merge request still shows the code
the review judged — that is the publisher's check against the merge request's head.

ONE rule, read by both surfaces: the review state carries its answer per finding
(`ReviewFinding.not_on_a_line_because`), so the page offers a line comment exactly
where the publisher will accept one, and the publisher applies it again to the STORED
review before posting. A copy in the page would drift, and the drift would show as a
preview the server refuses.
"""

from __future__ import annotations

from review_service.domain.finding import (
    CommentForm,
    Place,
    ReviewFinding,
    comment_form,
    no_place_because,
)


def not_on_a_line_because(finding: ReviewFinding) -> str:
    """Why this finding cannot hang on its line; EMPTY when it can.

    In words a person reads beside the finding in the publish preview, so each says
    what the finding IS rather than what the code checked. A finding with no place says
    why by its own cause (:func:`review_service.domain.finding.no_place_because`) — until
    ADR-171 every such finding read "the files it pointed at no longer differ from the
    base", which is true of none of the four causes.
    """
    places = finding.places
    if not places:
        return no_place_because(finding)
    if len(places) != 1:
        return "it points at several places, and stays one comment"
    line = places[0].line
    if line is None or comment_form(finding) is not CommentForm.INLINE:
        return "no line was recorded for its place"
    excerpt = finding.excerpt
    if excerpt is None:
        return (
            "its code was not kept with the review, so whether its line is new "
            "cannot be told"
        )
    index = line - excerpt.start_line
    if not 0 <= index < len(excerpt.lines) or not excerpt.lines[index].added:
        return (
            "it is on a line this change did not add, and a comment there needs the "
            "line's old number, which the review does not keep"
        )
    return ""


def line_place(finding: ReviewFinding) -> Place | None:
    """The one added line this finding hangs on, or ``None`` when it cannot hang on one."""
    if not_on_a_line_because(finding):
        return None
    return finding.places[0]
