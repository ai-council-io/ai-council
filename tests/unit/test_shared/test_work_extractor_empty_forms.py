"""Every empty form must be load-bearing, and none may eat a real explanation (AF-29).

`_BOILERPLATE` was dead: each alternative it listed (`wip`, `bump deps`, `fix typo`) is
shorter than `_MIN_RATIONALE_CHARS`, so the length bar rejected them all anyway. Measured over
this repository's whole history — 8 228 texts — the pattern rejected exactly ONE text, and the
length bar rejected that same one. A filter that cannot be the reason for any verdict is a
claim of protection that does not exist.

## Why this gate is derived from the table rather than written as cases

Both properties below iterate `_EMPTY_FORMS` itself, so a form added later is tested the day it
is added and cannot be added without its evidence:

* its `example` must be LONGER than the length bar and rejected anyway — otherwise the form is
  subsumed again and we are back where AF-29 started;
* its `counterexample` — the same shape with reasoning appended — must be ACCEPTED. That is not
  a hypothetical: the first version of the merge pattern ended in a greedy `.+`, and measuring
  it showed it rejected all ten of this repository's GitLab merge commits, whose bodies carry
  the merge request's description. It would have thrown away rationale in the name of filtering
  filler.
"""

from __future__ import annotations

import pytest
from ai_council_shared.work_extractor import (
    _BOILERPLATE,
    _EMPTY_FORMS,
    _MIN_RATIONALE_CHARS,
    _carries_reasoning,
    _EmptyForm,
    assess_work_unit,
)

from .test_work_extractor import _unit

_IDS = [form.name for form in _EMPTY_FORMS]


def test_the_table_is_not_empty() -> None:
    """A table emptied by a future cleanup would make both properties below vacuous."""
    assert _EMPTY_FORMS


@pytest.mark.parametrize("form", _EMPTY_FORMS, ids=_IDS)
def test_the_example_is_longer_than_the_length_bar(form: _EmptyForm) -> None:
    example = form.example
    assert len(example) >= _MIN_RATIONALE_CHARS, (
        f"{form.name!r}: its example is {len(example)} chars, so the length bar "
        f"already rejects it and this form adds nothing (that is exactly AF-29)"
    )


@pytest.mark.parametrize("form", _EMPTY_FORMS, ids=_IDS)
def test_the_example_is_rejected_as_rationale(form: _EmptyForm) -> None:
    assert not _carries_reasoning(form.example)


@pytest.mark.parametrize("form", _EMPTY_FORMS, ids=_IDS)
def test_the_same_shape_with_reasoning_is_accepted(form: _EmptyForm) -> None:
    counterexample = form.counterexample
    assert _carries_reasoning(counterexample), (
        f"{form.name!r} rejects {counterexample!r} — a form followed by an explanation is "
        f"an explanation, and this pattern is eating one"
    )


@pytest.mark.parametrize("form", _EMPTY_FORMS, ids=_IDS)
def test_a_merge_request_carrying_only_this_form_produces_no_draft(form: _EmptyForm) -> None:
    """End to end through the gate, not just through the regex."""
    verdict = assess_work_unit(_unit(description=form.example))
    assert verdict.worth is False
    assert verdict.reason


@pytest.mark.parametrize("form", _EMPTY_FORMS, ids=_IDS)
def test_the_same_merge_request_with_reasoning_does_produce_one(form: _EmptyForm) -> None:
    verdict = assess_work_unit(_unit(description=form.counterexample))
    assert verdict.worth is True


def test_short_labels_are_still_refused_by_the_length_bar_alone() -> None:
    """The removed alternatives lost nothing: length was already doing their work."""
    for noise in ("Bump deps", "fix typo", "WIP", "AC-17", "update", ".", "chore"):
        assert not _carries_reasoning(noise), f"{noise!r} was accepted as a rationale"


def test_the_pattern_is_built_from_the_table() -> None:
    """One structure, not two side by side: the regex has no alternative of its own."""
    for form in _EMPTY_FORMS:
        assert form.pattern in _BOILERPLATE.pattern


#: Texts as their GENERATORS emit them — the other side of the seam from `_EMPTY_FORMS`.
#: This is what keeps the table honest in the second direction: the parametrised tests above
#: demand evidence for every form that EXISTS, and this one fails if a form is deleted, so
#: coverage cannot be reduced silently by shrinking the table.
#:
#: Each entry names the tool that produces it, because that is what makes it a fact rather
#: than an invention.
_AS_TOOLS_EMIT_THEM: tuple[tuple[str, str], ...] = (
    ("git merge / GitLab merge button",
     "Merge branch 'feat/branch-name-suggestion' into 'stable'"),
    ("git merge --no-ff on a fetched branch",
     "Merge remote-tracking branch 'origin/release/1.12' into stable"),
    ("git revert (subject)", 'Revert "fix(distribution): repair the installer bundle"'),
    ("git revert (body)",
     "This reverts commit 5376894ab0f1c2d3e4f5061728394a5b6c7d8e9f."),
    ("dependabot", "Bump @types/node from 20.11.5 to 20.11.6 in /ui"),
    ("renovate (conventional prefix)",
     "chore(deps): bump betterproto from 2.0.0b6 to 2.0.0b7"),
    ("release tooling", "chore(release): release v1.14.0 (2026-08-18)"),
    ("git cherry-pick -x",
     "Cherry-picked from commit 5376894ab0f1c2d on branch 'release/1.12'"),
    ("forge web editor", "Update infrastructure/docker-compose.override.yml"),
)


@pytest.mark.parametrize(("generator", "text"), _AS_TOOLS_EMIT_THEM, ids=[
    g for g, _ in _AS_TOOLS_EMIT_THEM
])
def test_text_a_tool_wrote_is_never_a_rationale(generator: str, text: str) -> None:
    assert len(text) >= _MIN_RATIONALE_CHARS, (
        f"{generator}: this sample is short, so it proves nothing about the forms — "
        f"replace it with a real one"
    )
    assert not _carries_reasoning(text), (
        f"{generator} produces {text!r}, which now passes as an explanation — a form "
        f"covering it was removed or narrowed"
    )
