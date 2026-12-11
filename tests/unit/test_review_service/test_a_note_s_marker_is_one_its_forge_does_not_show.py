"""A published note carries its marker in a form its forge does not show (ADR-213).

The merge request is the publication journal (ADR-156): every note this service writes ends in
a marker naming the findings it holds, and reading the notes back finds it. GitLab and GitHub
drop an HTML comment from the rendered note. Bitbucket escapes HTML, so the same comment would
be shown to every reader of the pull request as a line of hex. There the marker is a CommonMark
link reference definition — ``[//]: # (…)`` defines a link nothing uses and renders as nothing.
How Bitbucket renders it was not measured on a live Bitbucket; it is CommonMark's rule.

The journal reads both forms on every forge: a note is what it says, whichever forge it sits on.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.forge.v1 import ForgeMrNote
from ai_council_shared.forge_providers import FORGE_PROVIDERS, NoteMarker
from review_service.publication import MergeRequest, Publisher, marker, published_in

from tests.unit.test_review_service.test_a_merge_request_is_its_own_publication_journal import (
    _BODY,
    _Forge,
)

_A, _B = "a" * 64, "b" * 64
_PR = MergeRequest(
    user_id="u-publisher", provider="bitbucket", provider_repo_id="acme/widgets", provider_mr_id="7",
)


def _note(body: str) -> ForgeMrNote:
    return ForgeMrNote(provider_note_id="1", author_username="owner", body=body)


def test_a_bitbucket_marker_is_a_link_reference_nothing_renders() -> None:
    assert marker((_B, _A), "bitbucket") == f"[//]: # (ai-council-review: {_A} {_B})"


def test_a_gitlab_and_a_github_marker_stay_an_html_comment() -> None:
    for provider in ("gitlab", "github"):
        assert marker((_A,), provider) == f"<!-- ai-council-review: {_A} -->", provider


@pytest.mark.asyncio
async def test_a_note_published_on_bitbucket_ends_in_its_marker_and_is_read_back() -> None:
    forge = _Forge()
    publisher = Publisher(forge)  # type: ignore[arg-type]

    outcome = await publisher.publish(_PR, body=_BODY, fingerprints=(_A, _B))

    [sent] = forge.created
    assert sent.body == f"{_BODY.rstrip()}\n\n[//]: # (ai-council-review: {_A} {_B})\n"
    assert "<!--" not in sent.body
    assert {p.fingerprint for p in await publisher.published(_PR)} == {_A, _B}
    assert outcome.recorded == (_A, _B)


@pytest.mark.parametrize("provider", sorted(FORGE_PROVIDERS))
def test_every_forge_s_marker_is_read_back(provider: str) -> None:
    """Derived from the list of forges: a forge added later is held by birth."""
    assert isinstance(FORGE_PROVIDERS[provider].note_marker, NoteMarker)
    held = published_in([_note(f"{_BODY}\n\n{marker((_A, _B), provider)}\n")])

    assert {p.fingerprint for p in held} == {_A, _B}


def test_the_journal_reads_both_forms_whichever_forge_it_is_on() -> None:
    held = published_in([
        _note(f"one\n\n<!-- ai-council-review: {_A} -->\n"),
        _note(f"two\n\n[//]: # (ai-council-review: {_B})\n"),
    ])

    assert {p.fingerprint for p in held} == {_A, _B}


def test_a_link_reference_quoted_inside_a_sentence_holds_nothing() -> None:
    """Only a line of its own is a link reference definition; quoted in prose it is shown as
    text, so it is not a marker this service wrote."""
    held = published_in([_note(f"the bot wrote [//]: # (ai-council-review: {_A}) at the end")])

    assert held == ()
