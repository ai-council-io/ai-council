"""One unit of work in, one knowledge DRAFT out (AM-11.1).

The same extractor serves both callers the roadmap names: the merge trigger (AM-11.2) and the
historical seeding (AM-11.3). Its output is always a draft, never a final entry — AM-6 exists
precisely so automatic capture cannot write into the trusted base.

## This must not become L11 again

L11 was an LLM pipeline that auto-summarised code, and it was DELETED because the summaries
were worthless: the code is already parsed into the graph, so restating it adds nothing. An
extractor that summarises a diff would rebuild that mistake under a new name.

What a diff cannot tell you is WHY. The rationale lives in the description, the review
discussion and the linked tickets. So this module:

* refuses a unit of work with no rationale material, however large its diff;
* accepts a small change that carries a real explanation;
* **carries the rationale verbatim** rather than writing prose about it. Assembling material
  for a writer is not the same as inventing a body, and only the first is safe here.

## The gate is the substance

The draft layer only helps if what lands in it is worth reviewing. Dependency bumps, formatting
passes and lockfile refreshes produce nothing a human should be asked to promote, and a review
queue full of those is a queue nobody opens. Every refusal carries its reason, because a silent
"no draft" is indistinguishable from the extractor never having run.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "WorkUnit",
    "Assessment",
    "assess_work_unit",
    "build_draft_proposal",
    "extract_ticket_refs",
    "is_followable_ref",
    "mr_work_ref",
]

#: Minimum length of a description before it can count as an explanation. Short messages in
#: this corpus are labels ("bump deps", "fix typo", "WIP"), not reasoning.
#:
#: This bar does most of the filtering, and `_EMPTY_FORMS` below exists for exactly what it
#: cannot see: machine-generated text that is long.
_MIN_RATIONALE_CHARS = 40

#: Paths that change constantly and explain nothing. Matched on the file NAME, so a
#: repository layout change does not silently re-admit them.
_CHURN_NAMES = frozenset({
    "uv.lock", "poetry.lock", "package-lock.json", "pnpm-lock.yaml", "yarn.lock",
    "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock",
})


@dataclass(frozen=True)
class _EmptyForm:
    """One shape of text that reads like an explanation and is machine-generated filler.

    The three fields are one structure on purpose (AF-29). A pattern list beside a table of
    examples is the same hand-maintained registry through an indirection, and its halves get
    out of step; here a form cannot exist without the evidence that it is needed.
    """

    name: str
    pattern: str
    #: A REAL instance, necessarily longer than `_MIN_RATIONALE_CHARS` — that length is the
    #: proof this form is not already handled by the length bar.
    example: str
    #: The same shape with actual reasoning appended, which must still be ACCEPTED. This is
    #: the failure that measurement caught: a greedy tail in the merge pattern rejected every
    #: GitLab merge commit, and those carry the merge request's description in their body.
    counterexample: str


#: Shapes that pass a length bar and explain nothing. Machine-generated, every one of them:
#: they come from `git merge`, `git revert`, dependency bots, release tooling and forge
#: "edit this file" buttons, so their wording is a tool's output format rather than a guess
#: about how people write.
#:
#: ## What was measured before choosing these (AF-29)
#:
#: Over this repository's whole history — 8 228 texts, 312 descriptions plus 7 916 discussion
#: lines — the previous pattern rejected exactly ONE text, and the length bar rejected that
#: same one. It was subsumed, not load-bearing: every alternative it listed (`wip`, `bump
#: deps`, `fix typo`) is shorter than `_MIN_RATIONALE_CHARS`, so those are gone rather than
#: kept as decoration.
#:
#: The forms below rejected ZERO of the 7 315 texts that pass the bar today, and that number
#: is the reason they are safe rather than a reason to drop them: this repository has no
#: dependency bot and no revert, while its merge commits all carry the merge request's
#: description — which is exactly the text a careless pattern would have eaten. A product
#: that seeds OTHER projects' histories meets those MRs by the dozen, and one whose entire
#: rationale is `chore(deps-dev): bump vite from 5.0.10 to 5.0.12 in /ui` becomes a draft in
#: the review queue today.
#:
#: Like the synonym map in `query_expansion`, this is a QUALITY list, not a correctness
#: registry: a shape nobody listed simply behaves as it does today. Social acknowledgements
#: ("LGTM, thanks — merging") were considered and left out deliberately: unlike a bot's
#: output they routinely PRECEDE real reasoning ("Thanks! I moved the guard into the
#: assembler because…"), and rejecting those would lose the rationale it was meant to filter.
_EMPTY_FORMS: tuple[_EmptyForm, ...] = (
    _EmptyForm(
        name="merge-branch",
        pattern=r"merge(d)?\s+(remote-tracking\s+)?branch\s+'?[\w./+-]+'?"
                r"(\s+(into|of)\s+'?[\w./+-]+'?)?",
        example="Merge branch 'feature/rbac-multitenancy' into 'stable'",
        counterexample=(
            "Merge branch 'feature/rbac' into 'stable' — the old role table stays because "
            "two customers read it directly."
        ),
    ),
    _EmptyForm(
        name="revert-quoted",
        pattern=r'revert\s+"[^"]*"',
        example='Revert "feat(knowledge): add the provisional layer"',
        counterexample=(
            'Revert "feat(knowledge): add the provisional layer" — the expiry predicate '
            "hid every draft on its second day."
        ),
    ),
    _EmptyForm(
        name="reverts-commit",
        pattern=r"this reverts commit\s+[0-9a-f]{7,40}\.?",
        example="This reverts commit 9f2c1e0e2a3b4c5d6e7f8091a2b3c4d5e6f70819.",
        counterexample=(
            "This reverts commit 9f2c1e0e2a3b4c5d. The watcher leaked one gRPC channel per "
            "task, so a long project ran out of file descriptors."
        ),
    ),
    _EmptyForm(
        name="dependency-bump",
        pattern=r"(chore(\(deps(-dev)?\))?:\s*)?bump\s+\S+\s+from\s+\S+\s+to\s+\S+"
                r"(\s+in\s+\S+)?",
        example="chore(deps-dev): bump vite from 5.0.10 to 5.0.12 in /ui",
        counterexample=(
            "Bump vite from 5.0.10 to 5.0.12 — 5.0.11 broke Tailwind v4 plugin resolution "
            "in the Docker build only."
        ),
    ),
    _EmptyForm(
        name="release-tag",
        pattern=r"(chore(\(release\))?:\s*)?release\s+v?\d+[\d.]*"
                r"(\s*\(\d{4}-\d{2}-\d{2}\))?",
        example="chore(release): release v1.14.0 (2026-08-18)",
        counterexample=(
            "Release v1.14.0 (2026-08-18) — first build that ships the diagram validator "
            "sidecar, so knowledge bodies are checked at write time."
        ),
    ),
    _EmptyForm(
        name="cherry-pick",
        pattern=r"(cherry[- ]pick(ed)?|picked)\s+(from\s+)?commit\s+[0-9a-f]{7,40}"
                r"(\s+(on|from)\s+branch\s+'?[\w./+-]+'?)?",
        example="Cherry-picked from commit 9f2c1e0e2a3b4c5d on branch 'release/1.2'",
        counterexample=(
            "Cherry-picked from commit 9f2c1e0e2a3b4c5d on branch 'release/1.2' because the "
            "hotfix has to ship before the rest of the branch is reviewed."
        ),
    ),
    _EmptyForm(
        name="file-touch",
        pattern=r"update(d)?\s+[\w./-]+\.\w+",
        example="Update infrastructure/docker-compose.override.yml",
        counterexample=(
            "Update infrastructure/docker-compose.override.yml so vector-service publishes "
            "the port its healthcheck probes."
        ),
    ),
)

#: Text that is ENTIRELY one of the empty forms. Built from `_EMPTY_FORMS` rather than written
#: out, so a form and its evidence cannot drift apart.
#:
#: Applied to text AFTER template scaffolding is stripped, and reached for every text at any
#: length — see `_carries_reasoning` for what makes that so, and for what does not.
#: Anchored at both ends and free of greedy tails:
#: a form followed by reasoning is reasoning, and the whole point is not to reject that.
_BOILERPLATE = re.compile(
    r"^\s*(?:" + "|".join(form.pattern for form in _EMPTY_FORMS) + r")\s*$",
    re.IGNORECASE,
)

#: Lines that belong to a merge-request TEMPLATE rather than to an explanation: markdown
#: headings, checklist items, horizontal rules, and the HTML comments templates ship with.
#: Stripping them is what makes a long-but-empty description measurable — the common real
#: case is a filled-in template whose prose is one word.
_SCAFFOLDING = re.compile(
    r"^\s*(#{1,6}\s|[-*]\s*\[[ xX]\]|-{3,}|<!--|\|)"
)

#: How a unit of work names the ticket it was done for: a bare `#123` (GitLab, Redmine,
#: GitHub) or a tracker key like `AC-17` (Jira, YouTrack).
#:
#: Extraction is generous and RESOLUTION is strict — a reference is only believed once a
#: ticket with that id is found in the project's own synced projection. That asymmetry is
#: what makes the false positives here cheap: `UTF-8` matches the key shape and simply
#: resolves to nothing. The three exclusions are the ones that would otherwise be common:
#: a markdown heading (`## Summary` — no digit follows), a URL fragment
#: (`…/pipelines#12` — a word character precedes the hash) and a colour literal
#: (`#1234ab` — a word character follows the digits).
_TICKET_REF = re.compile(
    r"(?<![\w#/])#(\d{1,7})(?![\w-])"
    r"|(?<![\w-])([A-Z][A-Z0-9]{1,9}-\d{1,7})(?![\w-])",
)


@dataclass(frozen=True)
class WorkUnit:
    """A completed unit of work, as either caller sees it.

    ``source`` is the provenance kind that will be recorded on the draft — ``mr`` from the
    merge trigger, ``seed`` from historical seeding (AM-10.1's vocabulary).
    """

    source: str
    identifier: str
    title: str
    description: str
    changed_files: list[str]
    commit_sha: str = ""
    discussion: list[str] = field(default_factory=list)
    #: Ticket MATERIAL, not ticket references: each entry carries what the ticket says, with
    #: its id in front (``"#17 Subject — the first lines of the body"``). A caller resolves
    #: references against the project's ticket projection and passes what it found; a bare
    #: id is dropped by the gate, because "#17" explains no more than an MR titled with its
    #: ticket number. See `extract_ticket_refs` for the other half of that contract.
    tickets: list[str] = field(default_factory=list)
    #: Whether a file list was OBTAINABLE for this unit of work. ``True`` (the default) keeps
    #: every existing caller strict: the merge trigger gets a diff, so an empty list there
    #: genuinely means "touched nothing substantive". The history seed gets no diff at all —
    #: `ListMergedMRs` carries none and a months-old working stand is gone — and a check that
    #: cannot be evaluated must not silently reject, or the whole seed becomes a no-op.
    files_known: bool = True


@dataclass(frozen=True)
class Assessment:
    """Whether this unit of work is worth a draft, and why not when it is not."""

    worth: bool
    reason: str


def _is_churn(path: str) -> bool:
    return path.rsplit("/", 1)[-1] in _CHURN_NAMES


def _substantive_files(unit: WorkUnit) -> list[str]:
    """Files a claim could rest on — churn excluded, order and duplicates settled."""
    return sorted({p for p in unit.changed_files if p.strip() and not _is_churn(p)})


def _prose_of(description: str) -> str:
    """The description with template scaffolding removed.

    A merge-request template is mostly headings and checkboxes. Measuring the raw text lets
    "## Summary\\n\\nUpdates deps.\\n\\n## Checklist\\n- [x] tests" pass a length bar while saying
    nothing, so the scaffolding comes off first and the remaining prose is what gets judged.
    """
    kept = [
        line.strip() for line in description.splitlines()
        if line.strip() and not _SCAFFOLDING.match(line)
    ]
    return " ".join(kept).strip()


def extract_ticket_refs(*texts: str) -> list[str]:
    """Ticket references named anywhere in this text, first mention first, deduplicated.

    Pure and side-effect free: it says which ids were MENTIONED, never whether they exist.
    The caller resolves them, and only a resolved ticket becomes rationale material — see
    `WorkUnit.tickets`.
    """
    seen: list[str] = []
    for text in texts:
        for match in _TICKET_REF.finditer(text or ""):
            ref = match.group(1) or match.group(2)
            if ref and ref not in seen:
                seen.append(ref)
    return seen


def _carries_reasoning(text: str) -> bool:
    """Whether this text explains something, rather than labelling it.

    One bar for all three kinds of material. It used to apply to the description only, while
    a discussion line or a ticket counted merely by being non-empty — which was survivable
    while `discussion` arrived from the merge trigger alone. The seed now fetches every MR
    note, so the common ones arrive too, and a draft whose entire rationale is "LGTM" is the
    entry that turns a review queue into one nobody opens.
    """
    prose = _prose_of(text)
    # The pattern is the ONLY thing that rejects any of the forms it lists: AF-29 rebuilt the
    # table from measurement and every example in it is longer than the bar (shortest: 44
    # chars), so the bar cannot see one. What matters is that the length check never
    # short-circuits to True -- that was the pre-AF-29 shape and it made the pattern's verdict
    # unreachable. The ORDER of the two checks is not itself load-bearing: measured by
    # mutation, `if len < bar: return False; return not _BOILERPLATE.match(...)` leaves every
    # gate green, because it still consults the pattern for every text long enough to matter.
    if _BOILERPLATE.match(prose):
        return False
    return len(prose) >= _MIN_RATIONALE_CHARS


def _ticket_material(entry: str) -> str:
    """What this ticket entry explains, or ``""`` when it is a reference and nothing more.

    The references are removed BEFORE judging, so `#17` cannot pad an otherwise empty entry
    towards the length bar, and the entry is then returned WHOLE — the reader of the draft
    needs the id to follow it back.
    """
    if not _carries_reasoning(_TICKET_REF.sub(" ", entry)):
        return ""
    return entry.strip()


def _rationale_parts(unit: WorkUnit) -> list[str]:
    """The pieces of text that explain WHY, in the order a reader would want them."""
    parts: list[str] = []
    if _carries_reasoning(unit.description):
        # The ORIGINAL text is carried, not the stripped prose: the scaffolding was removed
        # only to judge substance, and a reader of the draft should see what was actually
        # written.
        parts.append(unit.description.strip())
    parts.extend(line.strip() for line in unit.discussion if _carries_reasoning(line))
    parts.extend(material for ref in unit.tickets if (material := _ticket_material(ref)))
    return parts


def assess_work_unit(unit: WorkUnit) -> Assessment:
    """Whether this work is worth a draft.

    Two refusals, both deliberate:

    * **No rationale material.** A diff on its own is code, and the code is already in the
      graph — this is the L11 lesson, and the reason a 40-file change with an empty
      description produces nothing.
    * **Nothing substantive changed.** Only lockfiles, or no files at all.
    """
    files = _substantive_files(unit)
    if not files and unit.files_known:
        return Assessment(
            worth=False,
            reason=(
                "no substantive files changed (only dependency locks or nothing at all), "
                "so there is no claim for a draft to rest on"
            ),
        )
    if not _rationale_parts(unit):
        return Assessment(
            worth=False,
            reason=(
                "no rationale material — the description, discussion and tickets say nothing "
                "about WHY. A diff alone is code, and the code is already in the graph"
            ),
        )
    return Assessment(worth=True, reason="carries a rationale and touches substantive files")


def build_draft_proposal(unit: WorkUnit) -> dict[str, Any] | None:
    """A draft proposal for this unit of work, or ``None`` when the gate refuses it.

    Returns MATERIAL, not a finished entry: the title, the verbatim rationale, the files the
    claim rests on, the commit, and the provenance kind. Whoever writes the body — a human or
    a model — receives this; inventing prose here would be L11 with extra steps.

    ``provisional`` is always true. The output of automatic capture never enters the trusted
    layer directly (AM-6), and making that a field rather than a convention means a caller
    cannot forget it.
    """
    assessment = assess_work_unit(unit)
    if not assessment.worth:
        return None

    return {
        "title": unit.title.strip(),
        # Verbatim, joined — the writer sees exactly what the humans said.
        "rationale": "\n\n".join(_rationale_parts(unit)),
        "cited_files": _substantive_files(unit),
        "commit_sha": unit.commit_sha,
        "provenance_source": unit.source,
        "work_ref": unit.identifier,
        # Not negotiable: automatic capture produces drafts (AM-6).
        "provisional": True,
    }


def mr_work_ref(web_url: object, provider_mr_id: object) -> str:
    """The reference that identifies one merge request, in one shape (AF-122).

    Two producers write this field — the merge trigger (AM-11.2) and the history
    seed (AM-11.3) — and they disagreed on the fallback: one wrote ``mr:42``,
    the other a bare ``42``. The value is used as an identity (the seed's slot:
    "have we captured this unit of work already?") and rendered to humans as a
    link, so two shapes for one thing meant a slot that could miss and a link
    that could not be followed.

    The web URL wins when the forge gave one: it identifies the MR globally AND
    a human can click it. The prefixed id is the honest fallback — without a
    prefix a bare number is indistinguishable from anything else, and without an
    id at all two URL-less merge requests would share the empty slot and the
    second would be skipped as "already captured".
    """
    url = str(web_url or "")
    if url:
        return url
    ref_id = str(provider_mr_id or "")
    return f"mr:{ref_id}" if ref_id else ""


def commit_work_ref(repo_name: object, commit_sha: object) -> str:
    """The reference that identifies one COMMIT as a unit of work.

    A separate shape from `mr_work_ref`, and the separation is load-bearing twice over.

    **In the slot.** The slot answers "have we captured this unit already?". `mr_work_ref`'s
    URL-less fallback is ``mr:<id>``, so a commit routed through it would be filed as a merge
    request — a claim about where the work was reviewed, on a repository that has no forge to
    review it. Two units of work must never be able to share a slot, and two DIFFERENT KINDS
    of unit sharing one namespace is the cheapest way to arrange that they can.

    **In the link.** `is_followable_ref` decides whether a reference is rendered to a human as
    something to click. ``mr:1234`` at least names a thing a forge could show; a bare sha names
    nothing anyone can open, and pretending otherwise sends a reader looking.

    The repository name is carried because a sha is unique in practice and not by rule: one
    project can hold a fork of another of its repositories, or vendor the same history twice
    (ADR-046 makes a project a container of 0..N repositories). Without the name those two
    commits would share a slot and the second would be skipped as "already captured" — exactly
    the failure `mr_work_ref` records for the empty fallback.

    Empty when there is no sha: a unit with no identity gets no slot rather than the empty one.
    """
    sha = str(commit_sha or "")
    if not sha:
        return ""
    repo = str(repo_name or "")
    return f"commit:{repo}@{sha}" if repo else f"commit:{sha}"


def is_followable_ref(work_ref: str) -> bool:
    """Whether this reference can be rendered as a link a human can follow.

    Only an absolute http(s) URL can: a surface that turns ``mr:42`` into an
    href produces a relative link into its own origin, which lands the reader
    somewhere unrelated — worse than plain text, because it looks navigable.
    """
    return work_ref.startswith(("http://", "https://"))
