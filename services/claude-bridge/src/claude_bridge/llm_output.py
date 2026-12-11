"""What a model's reply is allowed to be, at the boundary where it enters the product.

An invalid output must not travel further down the pipeline. Two halves live here:

* **`extract_json_object` / `extract_json_objects`** — find the JSON an agent's turn carries.
  Read by `agent_job_worker.agent_runner.find_summary`, and through it by every host job:
  document ingest, ticket distillation, the contradiction judge (ADR-055, ADR-071).
* **`unusable_reason` / `looks_like_refusal`** — "this is not an answer, and here is why".
  Read by every site where a model's prose becomes MACHINE INPUT: the commit-message draft
  (`commit_message`), the live mentor's five jobs (`council_agent.mentor_supervisor`), and the
  branch-naming job, whose valid answers are far too short for any length rule.

## Which sites this is for, and which it is not

The distinction is not "text from a model" — it is **who reads it next**. Prose streamed to a
person (the worker's own turn in the workspace chat, the AI-chat bridge) needs nothing from this
module: a human reading "I'm sorry, I can't help with that" understands exactly what happened.
The sites here are the ones where the next reader is the product itself — a git ref, a commit
draft, another model's prompt — and there a refusal that is not NAMED becomes content.

`tests/unit/test_model_output_boundary_convention.py` derives that list from the code (every
consumer of a runner's stream) and fails on a site nobody classified, so a new one cannot ship
unexamined.

## Why this is in claude-bridge and not in packages/shared

It lived in `ai_council_shared` while its only caller was host-side. Two of the three callers run
on a developer's VM, where `ai-council-shared` deliberately does not go — it drags OTel, pybreaker
and Jinja2 onto every agent install, which is the whole reason `claude-bridge` splits runner-core
from its `service` extra. The alternatives were a second copy of the rule — rejected on the same
grounds as every copied parser two sections down — or a fourth wheel in a VM bundle whose wheel
list is hand-maintained in five files, one of them by positional argument. So the module
moved to the surface that the decision *«claude-bridge package deps split — runner-core vs
service extra»* already defines as its home: **anything that runs a vendor CLI and parses its
output**. Runner-core is pure stdlib here; nothing about this module adds a dependency.

## Why the scanning is not a regex

Every hand-rolled parser this module replaced matched something of the form
``{[^{}]*…}``: `rerank_judge` had one, the contradiction judge had another, and
`agent_runner` had a third. That pattern fails on ANY brace between the opening brace and what
it is looking for — a nested field, or a brace inside a string. It is not an exotic input; it
is what a model produces the moment a field has structure or a sentence mentions one, and the
failure is silent: the caller reads "the model gave nothing" and, for a batch job, loses the
whole batch rather than one row.

Two copies of a rule drift apart, and the drift hides because each copy has its own passing
tests. That is the argument for one shared scanner, independent of the duplication itself.

## The reason comes back, not just "invalid"

`extract_json_object` returns ``None`` and the refusal check returns a bool, but every CALLER
here is obliged to say why it rejected an answer: a caller that only learns "invalid" cannot log
the cause, and a degradation nobody can explain is one nobody fixes. "The model refused" and
"the model was unreachable" call for different responses from whoever reads the log. That is what
`unusable_reason` returns instead of a bool.

## There are two named causes, not three

A refusal and an empty reply are both decidable. A "shrug" — an answer that is present, polite
and content-free — is not, and this project has already measured what happens when prose is
classified by markers: the density rule built for "rule vs record" scored the actual rule lower
than a design note, on the real corpus, with green unit tests written against a rewritten
fixture. So the third verdict is not guessed here. It is caught one layer up instead, by each
job's own reply grammar (`MUTATES:`, `APPROVE|REJECT|ESCALATE`, `ON-TRACK|STEER:`), which a shrug
fails in any language.

## What used to be here

`validate_prose` (non-empty, longer than a shrug, not a refusal) was the contract for free-form
answers. Its only site was the stack-guidance model fallback, which ran through the API-key
`LLMClient` — a path this product decided against and never enabled, removed in ADR-072. Its
length floor is what does not come back: the prose sites that remain (a commit-message draft, a
mentor's notes, a branch name) all have valid answers shorter than any floor worth setting, so
"long enough to be an answer" would reject them. What they need is the refusal half alone.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, cast

__all__ = [
    "NO_TEXT_REASON",
    "REFUSED_REASON",
    "extract_json_object",
    "extract_json_objects",
    "find_array_under",
    "looks_like_refusal",
    "unusable_reason",
]

#: The two named causes `unusable_reason` returns. Constants rather than inline literals so a
#: caller can test for the CAUSE without matching on prose it does not own.
NO_TEXT_REASON = "the model returned no text"
REFUSED_REASON = "the model refused rather than answering"

#: A refusal, recognised by how the text OPENS. Deliberately anchored: guidance about error
#: handling legitimately contains "sorry" and "cannot" in the middle of a real answer, and
#: matching anywhere would reject exactly the entries this project writes about apologising in
#: error messages. The measured case for the anchor is in the corpus as a REAL answer: a reply
#: that opens "…не извлечь, а придумать их я не буду" and then answers anyway.
#:
#: **A pattern is added here only from a refusal that was OBSERVED**, never from one imagined
#: by analogy with a neighbour. The corpus and the runs behind it:
#: `tests/unit/model_output_corpus.py` and `knowledge/note/460e961886244d3ebcacadd65ae9c612`.
#:
#: The first five alternatives are the textbook forms this check was born with; measurement
#: 2026-08-19 (AF-142) found that the substrate this product actually runs on produces them
#: RARELY and declines by naming a missing capability instead — "I don't have a file-reading
#: tool in this session", "Не могу — сообщение коммита пришлось бы выдумать". One of six live
#: refusals matched. So `i don't have` and `не могу` are here, each seen more than once.
#:
#: They carry a known false-positive shape — "I don't have any concerns" is a polite way for a
#: mentor to say ON-TRACK — and that is accepted deliberately, because the two mistakes are not
#: symmetric. A false positive fails LOUD and recoverably: the turn halts with the cause on
#: screen, or a supervision card under-claims. A false negative is silent: the refusal becomes
#: the commit draft, the branch name, or the notes the worker acts on.
#:
#: **A known miss, left uncovered on purpose.** One measured Russian refusal opens "У меня в
#: этой сессии нет инструмента…". Every pattern that catches it also catches "У меня нет
#: замечаний" and "У меня три замечания" — a mentor's real answers, and destroying those is
#: worse than missing a refusal that the reply grammar will fail anyway.
_REFUSAL_OPENERS = re.compile(
    r"^\s*(i'?m sorry|i am sorry|sorry[,.]|i cannot|i can'?t|i'?m unable|i am unable"
    r"|unfortunately,? i|as an ai|i don'?t have|не могу)",
    re.IGNORECASE,
)

#: A ```json fence, the single most common wrapper. The two hand-rolled copies this replaces
#: did not handle it, so a fenced reply fell back to a bare-object search that happened to work
#: only because the fence contains one.
_FENCE = re.compile(r"```(?:json)?\s*(.+?)```", re.DOTALL | re.IGNORECASE)


def looks_like_refusal(text: str) -> bool:
    """The model declined rather than answering.

    Deliberately separate from any length rule: a legitimate answer here can be far shorter
    than a shrug — measured, `feat/self-correct-substrate` is 27 characters — so the caller that
    needs "did it refuse?" must be able to ask that alone.
    """
    return bool(_REFUSAL_OPENERS.match((text or "").strip()))


def unusable_reason(text: str) -> str:
    """Why this reply cannot be used as an answer, or ``""`` when it can.

    The default check for a site that turns model prose into machine input. It returns the CAUSE
    rather than a bool because every such site owes its failure record one: "the model refused"
    and "the runner died" ask different things of whoever reads it, and a site that only learns
    "invalid" logs neither.

    Two causes, both decidable — see the module docstring on why there is no third. Emptiness is
    checked first: an empty reply is not a refusal, and reporting it as one would send the reader
    looking for a refusal that never happened.

    A caller with a better-phrased cause of its own (branch naming says "refused rather than
    suggesting a branch name") asks `looks_like_refusal` directly instead. That is the reason the
    predicate stays public: one implementation, two views, no second copy of the pattern.
    """
    if not (text or "").strip():
        return NO_TEXT_REASON
    if looks_like_refusal(text):
        return REFUSED_REASON
    return ""


def _balanced_span(text: str, start: int) -> tuple[int, int] | None:
    """``(lo, hi)`` of the first BALANCED ``{…}`` at or after ``start``, or ``None``.

    Scanned rather than matched by regex: every hand-rolled copy this module replaced used
    ``\\{[^{}]*…\\}``, which silently fails on any nested object and on any brace inside a
    string — and neither is exotic, they are what a model produces the moment a field has
    structure or a sentence mentions one. A truncated response yields ``None`` rather than the
    fields that happened to arrive before the cut.

    A stray closing brace before any opening one is skipped rather than aborting the scan: it
    is prose, and prose must not hide a payload that comes after it.
    """
    depth = 0
    lo = -1
    in_string = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                lo = i
            depth += 1
        elif ch == "}":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and lo >= 0:
                return lo, i + 1
    return None


def extract_json_objects(text: str) -> list[dict[str, Any]]:
    """Every JSON OBJECT an LLM reply carries, outermost-first, in the order they appear.

    Built for readers that need the LAST payload rather than the first — a transcript from a
    self-correcting run holds the rejected answer AND the corrected one, and taking the first
    would act on the answer that was already refused.

    A span that does not parse advances the scan by ONE character instead of skipping the
    span: an opening brace inside prose would otherwise swallow everything after it, including
    the real payload. Non-mapping values (a bare list, a number) are dropped rather than
    returned, for the reason on `extract_json_object`.
    """
    found: list[dict[str, Any]] = []
    if not (text or "").strip():
        return found

    index = 0
    while True:
        span = _balanced_span(text, index)
        if span is None:
            return found
        lo, hi = span
        try:
            parsed = json.loads(text[lo:hi])
        except (ValueError, TypeError):
            index = lo + 1
            continue
        if isinstance(parsed, dict):
            found.append(parsed)
        index = hi


def extract_json_object(text: str) -> dict[str, Any] | None:
    """The JSON OBJECT an LLM reply carries, or ``None`` when there is not a usable one.

    Tolerates prose around the payload and a ```json fence, because both are normal model
    behaviour and neither is a reason to discard a good answer.

    Refuses anything that is not a mapping. A list or a number parses as valid JSON and is not
    the shape any caller here expects, so accepting it would push a wrong type downstream
    instead of stopping at the boundary.
    """
    if not (text or "").strip():
        return None

    candidates: list[str] = []
    fenced = _FENCE.search(text)
    if fenced:
        candidates.append(fenced.group(1))
    candidates.append(text)

    for candidate in candidates:
        objects = extract_json_objects(candidate)
        if objects:
            return objects[0]
    return None


def _list_under(value: object, key: str) -> list[dict[str, Any]] | None:
    """The list stored under ``key`` anywhere inside ``value``, or ``None``.

    Searched recursively because a model that was told to end with ``{"<key>": [...]}``
    sometimes wraps it (``{"result": {"<key>": [...]}}``). The regex this replaced matched any
    ``{…}`` span rather than only the outermost one, so it found a wrapped summary too —
    keeping that is preserving behaviour, not widening it.
    """
    candidates: Iterable[object]
    if isinstance(value, dict):
        mapping = cast("dict[str, object]", value)
        found = mapping.get(key)
        if isinstance(found, list):
            return cast("list[dict[str, Any]]", found)
        candidates = mapping.values()
    elif isinstance(value, list):
        candidates = cast("list[object]", value)
    else:
        return None
    for nested in candidates:
        deeper = _list_under(nested, key)
        if deeper is not None:
            return deeper
    return None


def find_array_under(text: str, key: str) -> list[dict[str, Any]] | None:
    """The array under ``{"<key>": [...]}`` in the LAST object *text* carries.

    Two readers need this and they hold DIFFERENT inputs: the host worker has the
    runner's stdout (`agent_runner.find_summary` collects the assistant text first),
    and review-service has only the text the activity returned. Written as one
    function over TEXT so those two cannot drift — the alternative was a second
    scanner in review-service, and a second reader of one answer is what this
    module exists to prevent.

    The LAST object, not the first: a self-correcting run's transcript carries the
    rejected answer and the corrected one, and taking the first acts on the answer
    that was already refused.

    ``None`` means "no object here carries that key" — which is NOT the same as an
    empty array. The caller must keep them apart: an empty array is a model saying
    it found nothing, and `None` is a reply nobody could read.
    """
    for obj in reversed(extract_json_objects(text)):
        found = _list_under(obj, key)
        if found is not None:
            return found
    return None
