"""Who reviews is the PROJECT's choice, made in one place and named by no caller (ADR-165).

The model string does two jobs: it reaches ``claude -p --model`` on the host worker, and
it SIGNS every verdict the run produces (it is folded into the fingerprint). A second
copy of it is therefore not a duplicated constant but a second answer to "who reviewed
this" — and two answers to one question drift with nothing to notice.

Until ADR-165 the answer was one constant, `DEFAULT_REVIEW_MODEL`, and FOUR callers sent
it: the review screen (through a TypeScript mirror), the MR sweep and two MCP tools.
Nobody could choose another reviewer, and each caller was one edit away from a reviewer
of its own. Now review-service reads the project's settings at the start of every run
(`review_service.domain.review_settings`, the one reader and the one list of what may be
chosen), and no request that starts a review can name a model at all.

## The four assertions, and what each is an input for

    1  no request that starts a review        DERIVED from the generated messages: a
       carries a model                        field added back to any of them fails here,
                                              whichever caller would have filled it
    2  no production source keeps a copy of   a caller with its own id is a reviewer
       an offered id                          identity nobody compares; the page draws
                                              its options from the server, so the
                                              browser needs no copy either
    3  every offered id names a VERSION       an alias (`sonnet`) means "the latest of
                                              that family" — a moving pointer
                                              serialised into a fingerprint as though
                                              stable
    4  the default is one of the offered      a default outside the list would be a
                                              reviewer no project can choose back

Assertion 3 is a property, not a list of forbidden aliases: a list would be a
hand-maintained registry, and the next alias the vendor ships would not be on it.

## What this gate does NOT do

It does not check that the host worker ACCEPTS an id. That was measured on 2026-09-24
with the worker's own invocation (see `review_settings`), and a subscription can change
after that; a refusal then arrives as the run's own FAILED state with the CLI's words.
It does not reach a config file or a script carrying an id — the smoke leg sets the
project's choice through the route, not a literal.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
from pathlib import Path
from typing import Any, cast

import betterproto
from ai_council_proto.ai_council.review import v1 as review_v1
from ai_council_shared import host_claude
from review_service.domain import review_settings
from review_service.domain.review_settings import BUILT_IN_REVIEW_MODELS, ReviewerOffer

_ROOT = Path(__file__).resolve().parents[3]
#: The modules that SHIP the built-in list. `host_claude` holds the literals — one list for the
#: reviewer, the knowledge reviewer, the distiller and the chat, since 2026-10-19 — and
#: `review_settings` builds its `ReviewModel`s from them. DERIVED from the modules, never spelled as
#: paths: when the list moved house this gate went red on a correct change, which is the shape a
#: hand-written path has.
_REGISTRIES = frozenset({
    Path(inspect.getfile(review_settings)).resolve(),
    Path(inspect.getfile(host_claude)).resolve(),
})

#: The requests that may carry a model: a project's settings writes — the person's choice itself.
#: One per kind of work a project chooses a model for (code review, ADR-165; knowledge review and
#: ticket distillation, KC-2.18), recognised by their shape rather than listed, so the next one is
#: covered without an edit here.
_SETTINGS_WRITE = re.compile(r"Set\w*SettingsRequest")
_THE_CODE_REVIEW_CHOICE = "SetReviewSettingsRequest"

#: Production source where a stray copy would hide. Tests are not swept: a fixture
#: naming a model states an input, it does not choose a reviewer.
_TREES = ("services", "packages", "ui/src")
_SUFFIXES = (".py", ".ts", ".tsx")

#: Literals of an offered id that answer a DIFFERENT question, each with its reason.
#: A new entry is a decision somebody writes down, not a line the sweep grows.
_NOT_A_REVIEWER = {
    # The host worker's own model for the jobs it runs on its own account — the
    # second pass, ingest, distill — used when the CLI names none, resolved once at
    # start-up and written back to its settings (`FALLBACK_CLAUDE_MODEL`,
    # `resolve_claude_model`). It never judges a review group: the worker refuses a
    # group that names no model (`_require_model`) rather than fall back to this.
    # That it equals today's default reviewer is a coincidence of dates. The literal
    # moved here from `config.py` on 2026-10-19, when the CLI's own configuration
    # became the source of the list.
    "services/agent-job-worker/src/agent_job_worker/main.py",
    # And `config.py` still NAMES it, in the comment on the field `main` writes the
    # resolved model back into. The sweep reads a backticked id as a copy, and here it
    # is prose about that same fallback — the same exemption, not a second one.
    "services/agent-job-worker/src/agent_job_worker/config.py",
    # The keycloak measurement's AGENT model (`dev_bench.series.MODEL`): the owner fixed
    # one model and effort for both variants before the first run (2026-10-28), so the
    # series pins it rather than follow any project's review settings. It writes code;
    # it reviews nothing.
    "packages/eval-harness/src/ai_council_eval/dev_bench/series.py",
}


def _offered_ids() -> list[str]:
    """The BUILT-IN list: the literals this repository ships. An installation's own
    list (``AI_COUNCIL_REVIEW_MODELS``, ADR-166) is the operator's, read at startup and
    out of this sweep's reach — its version discipline is documented where it is set."""
    return [model.id for model in BUILT_IN_REVIEW_MODELS]


def _is_test(path: Path) -> bool:
    return ".test." in path.name or "__tests__" in path.parts or "e2e" in path.parts


#: The quotes an id can wear in a source file: a string in Python, TypeScript or a template
#: literal, and a backticked mention in a comment or a docstring — prose naming the id is a copy
#: of it too, because the next reader copies what they read.
_QUOTES = "\"'`"


def _ids_in(text: str, ids: list[str]) -> list[str]:
    """Which offered ids ``text`` spells out. ONE predicate for the sweep and for the check that
    every exemption still earns itself: two predicates drifted apart, and the stricter one failed
    an exemption whose file holds the id in a comment (2026-10-20)."""
    return [i for i in ids if any(f"{q}{i}{q}" in text for q in _QUOTES)]


def test_no_request_that_starts_a_review_carries_a_model() -> None:
    """Walked off the generated package, so a request added tomorrow is covered."""
    requests = [
        cls
        for name, cls in inspect.getmembers(review_v1, inspect.isclass)
        if issubclass(cls, betterproto.Message) and name.endswith("Request")
    ]
    assert len(requests) >= 10, (
        f"found only {len(requests)} request messages in ai_council.review.v1 — the "
        "walk is measuring itself, not the contract"
    )
    naming = sorted(
        cls.__name__
        for cls in requests
        # A betterproto message IS a dataclass at runtime; its base does not say so to pyright.
        if "model" in {f.name for f in dataclasses.fields(cast(Any, cls))}
    )
    # The positive control: the code review's own choice is found, so an empty walk cannot pass.
    assert _THE_CODE_REVIEW_CHOICE in naming, (
        f"{_THE_CODE_REVIEW_CHOICE} carries no `model` — the walk no longer sees the one request "
        "that must"
    )
    strays = [name for name in naming if not _SETTINGS_WRITE.fullmatch(name)]
    assert not strays, (
        f"{strays} carry a `model`. Only a settings write may: a request that starts a review "
        "and names its reviewer is a second answer to who reviewed, beside the project's choice"
    )


def test_no_production_source_keeps_a_copy_of_an_offered_id() -> None:
    ids = _offered_ids()
    offenders: list[str] = []
    swept = 0
    for tree in _TREES:
        for path in (_ROOT / tree).rglob("*"):
            if path.suffix not in _SUFFIXES or "__pycache__" in path.parts:
                continue
            if "proto-gen" in path.parts or "node_modules" in path.parts or _is_test(path):
                continue
            if path.resolve() in _REGISTRIES:
                continue
            swept += 1
            relative = str(path.relative_to(_ROOT))
            if relative in _NOT_A_REVIEWER:
                continue
            found = _ids_in(path.read_text(), ids)
            if found:
                offenders.append(f"{relative}: {found}")

    # The sweep's own positive control: a broken walk finds nothing and reads
    # exactly like a clean tree.
    assert swept > 500, (
        f"this sweep opened only {swept} files under {_TREES} — it is measuring "
        "itself, not the tree"
    )
    assert not offenders, (
        f"an offered model id is written out in {offenders}. The reviewer is the "
        "project's setting — read it through review-service, or take the options "
        "from GET /projects/{id}/review-settings"
    )


def test_every_exemption_still_holds_the_literal_it_excuses() -> None:
    """An exemption whose literal is gone is a hole a future copy walks through."""
    ids = _offered_ids()
    for relative in _NOT_A_REVIEWER:
        assert _ids_in((_ROOT / relative).read_text(), ids), (
            f"{relative} no longer holds an offered id; drop its exemption"
        )


def test_every_offered_id_names_a_version_rather_than_a_moving_alias() -> None:
    """`sonnet` is whatever is newest; `claude-sonnet-5` is one reviewer forever."""
    aliases = [i for i in _offered_ids() if not any(ch.isdigit() for ch in i)]
    assert not aliases, (
        f"{aliases} carry no version, so they are aliases — each means 'the latest "
        "model of that family', and the string is serialised into every verdict's "
        "fingerprint as though it were stable"
    )


def test_the_default_is_one_a_project_can_choose() -> None:
    assert ReviewerOffer.built_in().default in _offered_ids()
