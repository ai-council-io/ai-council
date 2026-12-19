"""The gate on the gate: the smoke must go red when an analysis does not finish.

`scripts/internal/e2e-smoke.sh` is the last thing between a release and production
(the release gate runs it before it builds anything), and its whole value rests on one
property: **it fails when the product is broken.** That property was false for as
long as the file existed. Its analysis check was

    # Should be PENDING, RUNNING, or COMPLETED — just verify it's uppercase
    if [[ "$FIRST_CHAR" =~ [A-Z] ]]; then  c green "  PASS  Status is uppercase: ..."

which passed on `ANALYZING`, passed on `FAILED`, and polled for six seconds
against an analysis that takes twenty. On 2026-08-18 every analysis on the
install was stuck at 61% for three days; this script would have printed
`PASS Status is uppercase: ANALYZING` for each one.

The fix was to assert the terminal state. What makes the fix durable is this
file: it plays a broken product to the real script and demands that the script
notices. Anyone who later "simplifies" the assertion back towards the form above
has to make these tests pass first, which cannot be done while they are wrong.

## How

The smoke talks to the API over HTTP and nothing else, so the API is replaced by
a scripted fake in-process. No stack, no docker, no Temporal: the subject here is
the script's VERDICT, not the pipeline — the pipeline is what the live gate
(`run-tests.sh e2e`) exercises. That split is deliberate; a test that needed the
real stack could not run in `run-tests.sh unit`, and `unit` is what
the release gate runs second.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from ai_council_shared.agent_budgets import (
    CONNECTION_CHECK_BUDGET_SECONDS,
    SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
)
from ai_council_shared.agent_job_contract import AGENT_JOB_QUEUE
from ai_council_shared.grpc_client import deadline_for_budget
from api_gateway.branch_memo import BRANCH_MEMO_TTL_SECONDS
from api_gateway.schemas.hook_machines import HookMachineReportBody, HookMachineResponse
from api_gateway.schemas.reanalyze import ReanalyzeFileResponse
from api_gateway.schemas.system_health import ConnectionCheckResponse, HostProcessView
from betterproto.casing import snake_case as _snake_case
from mcp_server.hook_delivery.project_lookup import lookup as project_lookup
from orchestrator_service.workflows.out_of_band import (
    OUT_OF_BAND_PICKUP_BUDGET,
    unreached_reason,
)
from review_service.domain.review_settings import (
    ReviewerOffer,
    UnusableReviewSettingsError,
    checked,
)
from review_service.servicer import _settings_to_proto

from tests.council_hooks_program import for_this_machine, stage_builds, this_machines_platforms
from tests.council_hooks_program import program as council_hooks_program
from tests.unit.test_hooks.rules_route import render_answer as render_rules_answer

REPO_ROOT = Path(__file__).resolve().parents[3]
SMOKE = REPO_ROOT / "scripts" / "internal" / "e2e-smoke.sh"

#: What the stand this gate imitates offers: an installation that names no models, as
#: the development stand and the smoke's own stack do (ADR-166).
_OFFER = ReviewerOffer.built_in()

ADMIN_EMAIL = "admin@ai-council.local"
ADMIN_PASSWORD = "admin"
TOKEN = "fake-access-token-for-the-smoke-gate"


def _shell_literal(script: Path, name: str) -> str:
    """Read a ``NAME="value"`` assignment out of a shell script.

    A password this fake answers to must come from the script it stands in for,
    never from a second literal here. The failure of a drifted one is silent and
    the wrong shape entirely: the login simply fails, the leg takes its DECLARED
    skip, and the gate stays green while asserting nothing about the road. Both
    comments below used to promise this and both restated the literal anyway.
    """
    found = re.search(rf'^{name}="([^"]*)"', script.read_text(), re.MULTILINE)
    if found is None:  # the fixture has gone stale against its own subject
        msg = f"{name} is no longer assigned in {script.name}"
        raise AssertionError(msg)
    return found.group(1)


#: The smoke's own non-admin user — created by section 5, logged in by the rights
#: leg. The smoke names the password once (`REG_PASSWORD`); so does this fake.
PROBE_PASSWORD = _shell_literal(SMOKE, "REG_PASSWORD")
PROBE_TOKEN = "fake-access-token-for-the-probe-user"
#: The literal leg 16y's rule forbids and its planted line carries, and where 16h's active line
#: carries it too (ADR-162). Read from the one file the fixture and the leg both source, for the
#: passwords' reason: the fake places the planted finding on whichever line of the leg's hunk
#: carries it, so a hunk that drifted away from the leg's own planted line number goes red.
REVIEWER_LEG = REPO_ROOT / "scripts" / "internal" / "review-reviewer-leg.sh"
REVIEWER_PLANTED = REPO_ROOT / "scripts" / "internal" / "review-planted-violation.sh"
REVIEWER_PLANTED_TOKEN = _shell_literal(REVIEWER_PLANTED, "REVIEWER_PLANTED_TOKEN")
REVIEWER_LINE_BRANCH = _shell_literal(REVIEWER_PLANTED, "REVIEWER_LINE_BRANCH")
REVIEWER_LINE_PATH = _shell_literal(REVIEWER_PLANTED, "REVIEWER_LINE_PATH")
_line_number = re.search(r"^REVIEWER_LINE_LINE=(\d+)$", REVIEWER_PLANTED.read_text(), re.MULTILINE)
assert _line_number is not None, "REVIEWER_LINE_LINE is no longer assigned in review-planted-violation.sh"
REVIEWER_LINE_LINE = int(_line_number.group(1))
#: Leg 16z's two probe names, read from the leg for the same reason: the fake routes a create to
#: its identity table BY NAME, and a restated name that drifted would send the leg's creates to
#: 16y's route instead — green or red by accident rather than by the product's behaviour.
CONVENTION_IDENTITY_LEG = REPO_ROOT / "scripts" / "internal" / "convention-identity-leg.sh"
IDENTITY_NAME_A = _shell_literal(CONVENTION_IDENTITY_LEG, "CONVENTION_IDENTITY_NAME_A")
IDENTITY_NAME_B = _shell_literal(CONVENTION_IDENTITY_LEG, "CONVENTION_IDENTITY_NAME_B")
#: Leg 16j's path rule (ADR-148), read from the leg for the identity names' reason: the fake routes
#: the create BY NAME, and a restated name that drifted would send it to 16y's route instead.
EXPORT_LEG = REPO_ROOT / "scripts" / "internal" / "export-leg.sh"
EXPORT_PATH_RULE_NAME = _shell_literal(EXPORT_LEG, "_EXPORT_PATH_RULE_NAME")
EXPORT_PATH_RULE_SLUG = _shell_literal(EXPORT_LEG, "_EXPORT_PATH_RULE_SLUG")
_PKG_A = "p1::python_package/proj.alpha"
_PKG_B = "p1::python_package/proj.beta"


@dataclass
class Graph:
    """What ``GET /projects/{id}/stats`` reports after the analysis.

    Zero is the interesting value: an analysis that reported COMPLETED and built
    nothing is the same class of lie as one frozen at a layer, and the status
    alone cannot tell them apart.
    """

    nodes: int = 53
    edges: int = 31
    #: The fixture's Rust crate (`smoke-fixture/ledger`) as `nodes_by_type` counts it — what Rust's own
    #: layers write; a run that never ran them still has the crate's files.
    nodes_by_type: dict[str, int] = field(default_factory=lambda: {"RustModule": 2, "RustFile": 2})

    #: What ``GET /projects/{id}/graph`` answers. The ego branch is a SECOND
    #: promise on the same RPC, and it shipped broken for as long as it existed
    #: (AF-98): nodes with empty ids and a hard-coded ``edges: []``. Two knobs,
    #: because the two halves of that defect fail differently — a canvas of
    #: unnamed boxes, and a neighbourhood that looks merely sparse.
    ego_named: bool = True
    ego_edges: int = 1
    #: How many nodes a start_fqn that resolves to NOTHING comes back with.
    #: Above zero means the resolver near-missed the caller into some other
    #: entity, which reads exactly like a hit.
    absent_nodes: int = 0


@dataclass
class AnalysisScript:
    """What ``GET /api/v1/analysis/{id}`` should answer, in order.

    The last entry repeats forever, which is how "stuck" is expressed: a single
    RUNNING reply that never becomes terminal, exactly as a workflow retrying a
    workflow task it cannot decode looks from outside.
    """

    replies: list[dict[str, Any]] = field(default_factory=list)
    graph: Graph = field(default_factory=Graph)
    #: The external analyzers this deployment connected, as the project's own
    #: ``GET /api/v1/projects/{id}/analysis-sources`` lists them (``kind: external``,
    #: beside the native analyser). Empty means it asked for none, which is what turns
    #: a reported degradation from a failure into a declared skip.
    sources: list[dict[str, Any]] = field(default_factory=list)
    #: What ``GET /projects/{id}/branches`` answers. Empty is the shape of a
    #: project whose repository is not a git tree — the smoke's own bundled
    #: fixture — and it must produce a DECLARED skip rather than a silent pass.
    branches: list[dict[str, Any]] = field(default_factory=lambda: [
        {"repo_id": "repo-1", "name": "main"},
        # The two lines the ADR-146 half of 16h picks by the listing's OWN fields —
        # the shape `GET /branches` hands back (`is_base`, `status`, `overlay`).
        {"repo_id": "repo-1", "name": "stable", "is_base": True, "status": "active",
         "overlay": {"computed_from": ""}},
        {"repo_id": "repo-1", "name": "feat/fresh", "is_base": False, "status": "active",
         "overlay": {"computed_from": ""}},
    ])
    #: What ``.../branches/{branch}/review-state`` answers, keyed by whether the
    #: branch is one this fake knows. The default is the LIVE behaviour, measured
    #: 2026-09-02: both answers are 200 with a null coverage, and only the reason
    #: separates "nobody looked" from "we could not tell".
    review_known_reason: str = ""
    review_ghost_reason: str = "the graph knows no branch 'x' in this repository"
    #: What ``GET /api/v1/admin/agent-impediments`` answers.
    #:
    #: The default is a MEASURED, healthy install — runs were examined, none was
    #: refused, and a horizon exists because the population does. Deliberately not
    #: the all-zero shape: over `runs_examined: 0` both value invariants in the
    #: smoke are true IDENTICALLY, so a fake that could only answer the easy way
    #: would leave the section green without measuring anything. The classes below
    #: feed it the two contradictions instead.
    impediments: dict[str, Any] = field(default_factory=lambda: {
        "impediments": [],
        "runs_examined": 12,
        "examined_since_seconds": 1_757_000_000,
    })
    #: What the DISPATCH hands back, and what the collection then reports. Two
    #: knobs because the road has two hops since 2026-09-10: an empty `run_id`
    #: means the dispatch started nothing (there is no run to collect), and a
    #: state other than COMPLETED means the collection has no result yet. Both
    #: are states the leg must report rather than read past.
    supplied_run_id: str = "smoke-review-run-1"
    supplied_run_state: str = "COMPLETED"
    #: What `GET .../review-runs/{id}` reports about the run's coverage. The
    #: defaults are what a correct product returns for source I4: a verdict that
    #: refuses to claim completeness, and the reason it refuses. They are two
    #: knobs rather than one because the two failures are different — a verdict of
    #: `covered` is the false maximum itself, an empty reason is the field this
    #: gateway hop has eaten four times — and one knob could not tell them apart.
    #: What `POST /projects/{id}/review-comments` answers the publish leg (R4).
    #:
    #: The defaults are MEASURED from the live gateway on a project whose merge
    #: request does not exist — 409 with a named cause — not invented here. Two
    #: knobs because the two failures are different facts:
    #:
    #:   publish_status 200   the gate POSTED a comment into somebody's repository.
    #:                        A release gate that publishes is worse than any defect
    #:                        it could catch, so this is its own assertion.
    #:   publish_detail ""    the refusal carries no cause. That is the shape this
    #:                        project forbids and the one it shipped on 2026-09-11:
    #:                        a bare 500 whose body said "Internal Server Error"
    #:                        while a comment had already been posted.
    #: What an UNAUTHENTICATED post gets, and what the leg's neighbour-path
    #: control gets. Separate knobs because they prove separate things: the first
    #: says the gate is mounted, the second says a ROUTE is behind it — and on the
    #: live gateway an unauthenticated call to a path that does not exist is ALSO
    #: 401, because the auth middleware answers before the router. Measured, and
    #: the reason the leg spends two calls where one looks sufficient.
    publish_unauthenticated: int = 401
    publish_neighbour_status: int = 404
    #: What `GET /projects/{id}/review-comments` — the merge request's publication
    #: journal — answers for coordinates that address no merge request. A refusal
    #: with its cause, like the POST beside it; `journal_status` 200 is the defect
    #: the leg exists to catch: an unreadable journal read as "holds nothing".
    journal_status: int = 409
    journal_detail: object = field(default_factory=lambda: {
        "error": "failed_precondition", "message": "forge HTTP 404",
    })
    #: What `POST .../branches/{branch}/review-branch` hands back, and what the
    #: run it names then reports.
    #:
    #: The DEFAULTS are a REFUSAL, not a run — deliberately, because that is what
    #: the product answers for the population this leg was written for: a branch
    #: nobody has analysed, which has no overlay and therefore no base to compare
    #: against. 24 of 74 branches on the development install carry one.
    #:
    #: Four knobs because four different things can go wrong and each has its own
    #: assertion:
    #:
    #:   branch_run_id + branch_reason both set   a handle carrying a run id AND a
    #:                                            cause: the caller is sent to poll
    #:                                            a run that does not exist
    #:   both empty                               the anomaly `_no_run` names — the
    #:                                            branch a two-fields-to-one-bool
    #:                                            simplification deletes first
    #:   branch_run_id set, run FAILS on the
    #:   unresolved-ends cause                    THE defect of 2026-09-11: the road
    #:                                            dispatched into a refusal it could
    #:                                            have answered for free, and the MR
    #:                                            sweep stamped a watermark on the
    #:                                            run id it got back
    #:   branch_status != 200                     the route is gone
    branch_status: int = 200
    branch_run_id: str = ""
    branch_reason: str = (
        "this line has no overlay base on record, so Council does not know which "
        "two commits a review would compare"
    )
    branch_run_state: str = "COMPLETED"
    #: ADR-165: the review road takes a body naming a model instead of refusing it — a
    #: caller that named a reviewer would then read another one's findings as its choice.
    branch_takes_a_model: bool = False
    branch_failure_reason: str = ""
    #: ADR-146: a refusal is a VALUE, and each line below has its own known answer.
    #: The defaults are the LIVE answers; each knob is the one way that line's
    #: marker can go red:
    #:
    #:   ghost_not_started ""                 the value never reached the wire — the
    #:                                        MR sweep and the page have prose only
    #:   base_not_started "LINE_NOT_ANALYSED" the base line promised an analysis no
    #:                                        pass runs — the defect this half caught
    #:   fresh_not_started ""                 a new line refused without its value
    #:   fresh_reason without the order       the first review refused, and nothing
    #:                                        ordered to make the next one possible
    ghost_not_started: str = "LINE_UNKNOWN"
    base_not_started: str = "LINE_IS_BASE"
    fresh_not_started: str = "LINE_NOT_ANALYSED"
    fresh_reason: str = (
        "this line has not been analysed yet: it has no overlay base on record, so "
        "Council does not know which two commits a review would compare. Nothing was "
        "reviewed and no watermark was written. Its analysis has been ordered: the "
        "next branch-overlay pass takes it first, and this same request reviews it "
        "once that lands. To have it sooner, sync the branches of this project."
    )
    #: The project section 16h builds for ITSELF when the smoke's own has no line of work —
    #: the bundled fixture is not a git tree on purpose, so on the gate's own stand that is
    #: every run. The listing is the shape the live gateway handed back for the gate's lines
    #: fixture (measured 2026-09-23): the base line, a line whose overlay the pass after the
    #: analysis built, and a line that pass left dormant because its commit is dated 2020.
    lines_branches: list[dict[str, Any]] = field(default_factory=lambda: [
        {"repo_id": "repo-lines", "name": "main", "is_base": True, "status": "active",
         "overlay": {"computed_from": ""}},
        {"repo_id": "repo-lines", "name": "smoke/active-line", "is_base": False,
         "status": "active", "overlay": {"computed_from": "fec9b256"}},
        {"repo_id": "repo-lines", "name": "smoke/dormant-line", "is_base": False,
         "status": "active", "overlay": {"computed_from": ""}},
    ])
    #: How that project's own analysis ends. Its OWN job, not the smoke's: one reply
    #: sequence shared by two analyses would let one scenario decide the other's.
    lines_analysis: dict[str, Any] = field(default_factory=lambda: _reply("COMPLETED", 100))
    #: The run `review-branch` starts on the line WITH an overlay — the arm of that road a
    #: line reaches only once both of its ends are on record.
    lines_run_state: str = "COMPLETED"
    lines_failure_reason: str = ""
    #: How the branch pass section 16h presses on that project ends (ADR-168). The pass lists the
    #: refs of the gate's host fixture when it STARTS — the lines project's repository is that
    #: fixture, read here as the sweep reads a local repository — and:
    #:   finished                  writes every line it listed and ends well
    #:   failed                    ends with `lines_pass_failure` and writes nothing
    #:   finished-without-writing  ends well and writes nothing: a pass that "landed" while its
    #:                             graph write did not happen
    #:   never-finishes            answers "still running" for ever
    lines_pass_outcome: str = "finished"
    #: The "still running" answers a pass gives before it ends — it ends right after the last one,
    #: between two requests, as a real run ends between two 60-second waits. One by default, so
    #: the control takes the road the production defect lived on: the pass outlives the first
    #: answer, and only a button that follows the run it was handed learns how it ended.
    lines_pass_running_answers: int = 1
    lines_pass_failure: str = (
        'the branch sweep went silent for 10 minutes while on "content merges: 1 of 3 targets '
        '(main)" and was stopped, so this pass did not bring the project\'s branches up to date'
    )
    #: The leg's own control: a product that knew the pushed line before any pass ran (read
    #: straight off the fixture) leaves the leg unable to tell what the pass did.
    lines_known_before_pass: bool = False
    #: How the hook's road answers the leg's read on the active line (KR-20). The listing above is
    #: what a pass builds once somebody reads on the line: a line pushed with its work on it and read
    #: on by nobody is still at the tip it was first recorded at, and no pass builds it (KR-19).
    lines_read_status: int = 200
    #: Section 14's pass on the smoke's OWN project. Since ADR-168 a failed pass is a 200 whose
    #: body says `failed`, so the status alone no longer tells it from a pass that worked.
    own_pass_failed: bool = False
    publish_status: int = 409
    publish_detail: object = field(default_factory=lambda: {
        "error": "failed_precondition", "message": "forge HTTP 404",
    })
    supplied_verdict: str = "unmeasurable"
    supplied_reason: str = (
        "the caller supplied this file list, so there is nothing to measure the "
        "review against"
    )
    #: What the same answer says about its SECOND pass — block B6's model half.
    #:
    #: Three knobs rather than one, because the three ways to lose this are
    #: different facts and a publisher acts on each differently:
    #:
    #:   the object is dropped   the hop that has eaten four fields on this
    #:                           gateway; the publisher gets nothing and cannot
    #:                           tell a checked run from an unchecked one
    #:   the outcome is SKIPPED  no judge is configured — the state every run in
    #:                           this product was in until the judge existed
    #:   the count is ABSENT     "nobody looked". A `0` beside it means "checked,
    #:                           nothing refuted", and that is the one answer
    #:                           that lets a run publish itself unconfirmed
    #:
    #: The defaults are the LIVE shape, measured 2026-09-02 against the running
    #: stack on an empty file list: a pass with no findings to re-check is
    #: COMPLETE rather than skipped, so it performs and removes nothing.
    supplied_pass_present: bool = True
    supplied_pass_outcome: str = "performed"
    supplied_pass_dropped_by_model: int | None = 0
    #: What the same answer says about the RULES the run had to judge against.
    #:
    #: The discriminating state is PRESENCE. Zeros are honest on this input — an
    #: empty file list builds no unit — while `null` means "this run recorded no
    #: reach at all", which every stored run predating the field legitimately
    #: carries. Folding them hands a reader "the project has no rules" where the
    #: truth is "we did not measure".
    supplied_reach_present: bool = True
    #: The fourth number, orthogonal to the three buckets: units whose file has
    #: no base node, so no entity-scope rule COULD bind. Its own knob because
    #: losing it is a different loss — the run still reports reach, and only the
    #: statement that part of the rulebook was unreachable disappears.
    supplied_reach_unreachable: int | None = 0
    #: Leg 16y (R3): the road of a REAL review — a rule planted, a diff breaking it, a run that
    #: judges. One knob per way the road breaks, each with its own marker. The defaults are what
    #: a working product answers the leg: the rule is accepted, a run starts and completes, its one
    #: unit is judged, a finding lands on the planted line — beside a second finding placed
    #: elsewhere, because a live run over the seeded rules raises those too, and a fake answering
    #: only the planted finding could not tell "a finding on that line" from "some finding".
    reviewer_rule_code: int = 201
    reviewer_run_id: str = "smoke-reviewer-run-1"
    reviewer_run_state: str = "COMPLETED"
    reviewer_failure_reason: str = ""
    reviewer_failed_units: int = 0
    #: Where the planted finding lands, relative to the line of the leg's hunk that carries the
    #: literal its rule forbids: 0 is ON it, anything else is the reviewer quoting a neighbour.
    #: None drops the planted finding and keeps the other.
    reviewer_planted_offset: int | None = 0
    reviewer_pass_outcome: str = "performed"
    #: What the planted finding says about itself (ADR-160): the name the reviewer gave it, and
    #: whether the code it was placed on crossed with it. A working product answers both.
    reviewer_planted_title: str = "Release gate marker ships"
    reviewer_planted_excerpt: bool = True
    #: ADR-165: who signed the supplied run. Empty is the healthy product — the model in
    #: force for the project when the run was dispatched; a name is a product that signed
    #: with another reviewer than the one its settings say.
    reviewer_signed_by: str = ""
    #: Leg 16y's line half (ADR-162): the same rule reviewed on 16h's active line, whose STORED
    #: finding a person marks "not an issue" and restores. The defaults are the product as
    #: measured on the stand 2026-09-24 (git_test): the mark answers 200 with its snapshot, the
    #: queue moves the finding from `by_severity` to `dismissed_count`, the review state carries
    #: the mark, and the restore answers `{"removed": 1}`. One knob per way that promise breaks.
    line_review_state: str = "COMPLETED"
    #: ADR-165 on the line half. What `PUT review-settings` answers (the leg chooses the
    #: line's reviewer before it reviews), who the stored review is signed by (empty: the
    #: model chosen), and whether its findings are written in English whatever was chosen.
    review_settings_code: int = 200
    line_signed_by: str = ""
    line_written_in_english: bool = False
    #: ADR-166: who the endpoint said ANSWERED the line's review (`coverage.answered_by`).
    #: None is the healthy product — the model that ran, which is the one it signed with; a map
    #: is a product whose worker reported another model, or (empty) nothing at all.
    line_answered_by: dict[str, int] | None = None
    #: The rule planted on 16h's project, and the line review's dispatch — each refusable on
    #: its own, so a refusal there is never read as a reviewer that found nothing.
    line_rule_code: int = 201
    line_dispatch_refused: bool = False
    #: Whether the line's stored review holds the finding on the planted line.
    line_planted_stored: bool = True
    dismiss_status: int = 200
    #: The queue keeps grading a marked finding — the card and its merge check still block.
    queue_counts_marked: bool = False
    #: The review state carries the mark on the finding — what the change's page reads.
    state_shows_mark: bool = True
    restore_status: int = 200
    #: The restore answers `removed: 1` and leaves the mark in place.
    restore_keeps_mark: bool = False
    #: What `POST /review-comments` answers a LINE comment for a line with no stored review.
    #: MEASURED on the stand 2026-09-24: 409 in the review's own words, before any forge call.
    #: `forge HTTP 404` here is a server that asked the forge first, or placed from the request.
    publish_line_status: int = 409
    publish_line_detail: object = field(default_factory=lambda: {
        "error": "failed_precondition",
        "message": (
            "there is no stored review of smoke/no-review-on-this-line to place comments by: "
            "the graph knows no branch 'smoke/no-review-on-this-line' in this repository, so "
            "whether it was reviewed cannot be answered"
        ),
    })

    def next_reply(self, served: int) -> dict[str, Any]:
        index = min(served, len(self.replies) - 1)
        return self.replies[index]


def _reply(
    status: str,
    percent: int = 0,
    layer: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "job_id": "job-1",
        "status": status,
        "progress_percent": percent,
        "current_layer": layer,
        "error_message": error,
        "repo_heads": None,
    }


HOOKS_DIR = REPO_ROOT / "scripts" / "hooks"
INSTALLER = REPO_ROOT / "scripts" / "install-hooks.sh"


@dataclass
class HooksChannel:
    """What the UI origin serves to the install one-liner (section 16p).

    Three artefacts, each a knob: the installer text, the hooks archive (built
    here from the tree exactly as `stage-agent-files.sh` builds it, minus the
    files a mutation removes) and the digest the self-update compares against.
    The installer inside the archive is the SAME text as the served one — the
    leg declares a skip when the two disagree, so a mutation that changed only
    the served copy would be reported as stand skew rather than as red.
    """

    installer_text: str = field(
        default_factory=lambda: INSTALLER.read_text(encoding="utf-8"),
    )
    #: The Windows loader the origin serves at `/install-hooks.ps1` (HK-D16); this tree's by default.
    windows_loader: bytes = field(
        default_factory=lambda: (REPO_ROOT / "scripts" / "install-hooks.ps1").read_bytes(),
    )
    archive_lacks: tuple[str, ...] = ()
    #: The hook program's builds (HK-2), as the recipe lays them out: this machine's is the real
    #: program, the others stand-ins. `False` packs none, as an archive from before HK-2;
    #: `builds_lack` leaves out the named platforms' builds.
    carries_builds: bool = True
    builds_lack: tuple[str, ...] = ()
    #: This machine's build when it is not the real program: a script that answers `version`
    #: and knows no hook, as a build from before a hook moved onto the program would.
    this_build: str | None = None
    archive_code: int = 200
    digest_lies: bool = False
    # What the wiring asks of the gateway and of /mcp (section 16p, `wiring[...]`).
    key_refused: bool = False
    mcp_code: int = 200
    keys: dict[str, str] = field(default_factory=dict)
    revoked: list[str] = field(default_factory=list)
    # What computers reported themselves (16p, `hooks-install[machine-reported]`), keyed by the raw
    # key they reported under and the computer's id, as the real table keys a row by its owner.
    machines: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    # What the origin answers under `/mcp/hooks/` (16p, `hooks-install[renders-through-the-origin]`):
    # mcp-server's routes when nginx proxies the location, and nginx's own fallback — the UI's index
    # page, 200 `text/html`, as measured on 2026-11-12 before the location existed — when it does not.
    hook_routes_proxied: bool = True
    #: The project's rules the rules route renders, shaped as `GET /conventions/project-scope` answers.
    rules: list[dict[str, str]] = field(default_factory=lambda: [
        {"name": "smoke-rule", "severity": "must", "scope": "project", "fqn": "convention/smoke-rule",
         "description": "A rule served through the origin, for leg 16p."},
    ])
    _archive: bytes | None = field(default=None, repr=False)

    def archive(self) -> bytes:
        if self._archive is None:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                for pkg in ("ai-council-conventions",):
                    for path in sorted((HOOKS_DIR / pkg).rglob("*")):
                        if path.is_dir() or "__pycache__" in path.parts or path.suffix == ".pyc":
                            continue
                        rel = path.relative_to(HOOKS_DIR).as_posix()
                        if rel in self.archive_lacks:
                            continue
                        tar.add(path, arcname=rel)
                data = self.installer_text.encode("utf-8")
                info = tarfile.TarInfo("install-hooks.sh")
                info.size = len(data)
                info.mode = 0o755
                tar.addfile(info, io.BytesIO(data))
                if self.carries_builds:
                    with tempfile.TemporaryDirectory() as scratch:
                        builds = for_this_machine(self.this_build or council_hooks_program())
                        builds.update(dict.fromkeys(self.builds_lack))
                        tar.add(stage_builds(Path(scratch), builds) / "ai-council-builds", arcname="ai-council-builds")
            self._archive = buf.getvalue()
        return self._archive

    def digest(self) -> str:
        if self.digest_lies:
            return "0" * 64
        return hashlib.sha256(self.archive()).hexdigest()


#: The id this fake hands the project section 16h builds for itself — `project-<name>`, and
#: the leg names it `smoke-review-lines-<run tag>` — plus that project's analysis job and the
#: run `review-branch` starts on its line with an overlay. Separate ids because one answer
#: shared by two projects would let one scenario decide the other's.
_LINES_PROJECT = "project-smoke-review-lines"
_LINES_JOB = "job-review-lines"
_LINES_RUN = "smoke-lines-run"
#: Leg 16y's REAL review of that project's active line (ADR-162) — its own run, because 16h's run
#: on the same line asks for a model the worker refuses, and one answer for both would let one
#: leg's scenario decide the other's. Its two stored findings: the planted one, and one placed
#: elsewhere, since a live run over the seeded rules raises those too.
_LINES_REVIEW_RUN = "smoke-lines-review-run"
_LINE_PLANTED_FP = "1d" * 32
_LINE_OTHER_FP = "2e" * 32


def _pushed_row(name: str) -> dict[str, Any]:
    """A line a pass wrote for the lines project: live, not the base, its overlay not built."""
    return {"repo_id": "repo-lines", "name": name, "is_base": False, "status": "active",
            "overlay": {"computed_from": ""}}


def _pass_answer(**overrides: Any) -> dict[str, Any]:  # noqa: ANN401
    """What `POST /projects/{id}/branches/sync` answers — every key the route returns.

    The key set is held against the route itself by
    `test_the_stubs_pass_answer_carries_every_key_the_route_returns`: a stub answering less than
    the real route would let the smoke pass against a shape production cannot send.
    """
    answer: dict[str, Any] = {
        "repos_synced": 1, "branches_upserted": 0, "edges_written": 0, "marked_deleted": 0,
        "refused": [], "errors": [], "still_running": False, "failed": False, "failure": "",
        "run_id": "", "workflow_id": "", "overlays_ordered": 0, "overlays_rebuilt": 0,
        "nothing_to_sweep": False, "overlays_deferred": 0, "overlays_dormant": 0,
        "overlays_inactive": 0, "branches_pending": 0, "converged": True,
        "anchors_readmitted": 0, "anchors_undecided": 0, "deletions_deferred": 0,
        "content_merges_unchecked": 0,
    }
    answer.update(overrides)
    return answer


def _project_of(path: str) -> str:
    """The project id in a `/api/v1/projects/<id>/…` path."""
    return path.split("/api/v1/projects/", 1)[-1].split("/", 1)[0]


class _FakeCouncil(BaseHTTPRequestHandler):
    """Answers every endpoint the smoke calls, and only those.

    Deliberately strict about auth and about the duplicate-user case: the smoke
    asserts 401 and 409 there, so a fake that answered 200 to everything would
    let those assertions pass for the wrong reason and quietly reduce this file
    to a test of the analysis branch alone.
    """

    script: AnalysisScript
    served: int = 0
    #: What the install one-liner fetches (section 16p). Always set per run by
    #: `_run_smoke`; annotated here so the handler reads a declared attribute.
    hooks_channel: HooksChannel
    #: Whether a branch sweep has run against this fake yet (audit AF-204). The
    #: smoke asserts BOTH sides of it — "a never-swept project says so" before,
    #: and a journalled row after — so a fake that always answered `found: true`
    #: would make the control pass for the wrong reason and reduce that section
    #: to a test of one branch.
    swept: bool = False
    #: Knobs for the rights leg (R5). Each is one mutation, and each must redden
    #: exactly one assertion — a knob that reddens everything proves less than one
    #: that reddens its own case.
    #: Knobs for the reanalysis leg (16r). Declared here, not merely injected by
    #: `_run_smoke`, so the handler reads a DECLARED attribute — pyright is the
    #: only instrument in this repository that can name a typo in one of these,
    #: and it can only do so against a declaration.
    #:
    #: `reanalyze_root` is the analysed fixture on disk. The search answer is
    #: derived from it rather than from a constant, because the leg CHANGES that
    #: directory — writes a module, then deletes it — and a constant answer could
    #: not tell "the class appeared" from "the class never left".
    reanalyze_root: str = ""
    reanalyze_accept_code: int = 202          #: -> reanalyze[accepted]
    reanalyze_accept_status: str = "accepted" #: -> reanalyze[accepted]
    reanalyze_never_appears: bool = False     #: -> reanalyze[appears]
    reanalyze_never_disappears: bool = False  #: -> reanalyze[disappears]
    #: Knobs for the tracing leg (16t). The stub plays BOTH ends the leg talks to — the
    #: gateway's semantic search and Jaeger's query API — and builds the trace it reports from
    #: the `traceparent` the search actually carried, so a leg that stopped sending the header
    #: is told "trace not found" here exactly as Jaeger would tell it.
    tracing_jaeger_down: bool = False          #: -> tracing[collector-answers]
    tracing_jaeger_is_a_web_page: bool = False #: -> tracing[collector-answers]
    tracing_trace_never_arrives: bool = False  #: -> tracing[request-is-traced]
    tracing_stops_at_gateway: bool = False     #: -> tracing[crosses-a-hop]
    traceparents: list[str] = []  # noqa: RUF012
    #: Records of the real-reviewer leg (16y). Not knobs — what the leg SENT, so a test holds
    #: it to its own claims: which model it named, which rule it planted and then removed, and
    #: the diff the planted finding is placed from. Its knobs live on `AnalysisScript`.
    reviewer_diff: dict[str, Any] = {}          # noqa: RUF012
    #: 16y's line half: the models `review-branch` was asked for on 16h's project, and the
    #: fingerprints marked "not an issue" there. Fresh per run.
    line_review_models: list[str] = []          # noqa: RUF012
    line_marks: set[str] = set()                # noqa: RUF012
    reviewer_models: list[str] = []             # noqa: RUF012
    #: ADR-165: each project's chosen reviewer, as the settings store holds it, and every
    #: write the leg made — (project, body) — in order, with the reads of 16h's line run
    #: counted before the first write to the lines project.
    review_settings: dict[str, dict[str, str]] = {}  # noqa: RUF012
    settings_writes: list[tuple[str, dict[str, Any]]] = []  # noqa: RUF012
    lines_run_reads: int = 0
    lines_run_reads_before_choice: int = -1
    #: Section 16h's branch pass (ADR-168), as the orchestrator runs it: runs by id — the refs each
    #: listed when it started, the "still running" answers it has left, whether it is still open —
    #: the lines the finished ones wrote, the host fixture they read, and every body the button
    #: sent. Records, fresh per run: a run left by an earlier scenario would be joined by this one.
    lines_passes: dict[str, dict[str, Any]] = {}  # noqa: RUF012
    lines_pass_requests: list[dict[str, Any]] = []  # noqa: RUF012
    pushed_lines: list[dict[str, Any]] = []  # noqa: RUF012
    lines_host: str = ""
    #: (moment, branch) of each read on a line of 16h's project through the hook's road (KR-20).
    lines_reads: list[tuple[float, str]] = []  # noqa: RUF012
    reviewer_rules: list[dict[str, Any]] = []   # noqa: RUF012
    reviewer_rules_deleted: list[str] = []      # noqa: RUF012
    #: Leg 16z (ADR-141). The knob names HOW create can lose a rule's identity — each value is
    #: one way the pre-ADR-141 product broke it, and each reddens its own marker. The table is
    #: what the leg created, keyed by identity: a record, fresh per run, so a test holds the leg
    #: to deleting what it made rather than to saying it did.
    convention_identity: str = "healthy"
    identity_conventions: dict[str, dict[str, Any]] = {}  # noqa: RUF012
    probe_login_fails: bool = False   #: -> the leg's DECLARED skip
    #: Section 4b (OC-6.11): failed sign-ins one e-mail may make before the stub answers 429, as the
    #: gateway does; 0 is the gateway before the limit. The count is a record, fresh per run.
    sign_in_failure_limit: int = 10
    failed_sign_ins: dict[str, int] = {}  # noqa: RUF012
    probe_token_dead: bool = False    #: -> rights[token-alive]
    probe_sees_project: int = 404     #: -> rights[project-hidden] when set to 200
    admin_sees_project: int = 200     #: -> rights[control-visible] when set to 404
    probe_projects: list[dict[str, Any]] = []          # noqa: RUF012
    #: Knobs for the export leg (16j). The bundle's own name and count are what
    #: the leg cross-checks, so each is separately mutable.
    #: Reports the smoke WROTE during this run, in order. A store rather than a
    #: knob: section 15c posts, reads its own words back, dismisses, and reads
    #: again, so a fake that answered a canned listing would let every assertion
    #: pass without the write ever having happened — the shape this file exists
    #: to refuse.
    written_reports: list[dict[str, Any]] = []         # noqa: RUF012
    #: -> the two value invariants of section 15c. `True` reproduces the gateway
    #: hop dropping the reported half: the row still appears, the count is still
    #: right, and only the agent's own words are gone. That is the failure this
    #: repository has now paid for six times, and no path knob can reach it.
    reports_lose_their_author: bool = False
    #: -> "an operator can take a handled report off the page". A dismissal that
    #: answers `false` for a row that IS there looks, from the smoke, exactly like
    #: an already-tidy page.
    dismissal_is_a_noop: bool = False
    #: Knobs for the MR-watch leg (16m). Each names the way step 6's switch can
    #: go quiet, and each must redden exactly its own marker: the failures are
    #: independent, and a knob that reddened all three would prove only that the
    #: leg runs.
    mr_watch_says_no: bool = False          #: -> mr-watch[switch-answers-yes]
    mr_watch_stamp_missing: bool = False    #: -> mr-watch[switch-stamps]
    mr_watch_field_dropped: bool = False    #: -> mr-watch[window-reaches-the-reader]
    mr_watch_off_keeps_stamp: bool = False  #: -> mr-watch[switch-off-clears-the-window]
    export_bundle_name: str = "smoke-test"   #: -> export[names-its-project]
    export_conventions: int = 12             #: -> export[carries-content] at 0
    listed_conventions: int = 12             #: -> export[counts-agree] when it differs
    probe_sees_export: int = 404             #: -> export[hidden-from-outsider] at 200
    #: What the OWNER's export answers. The one assertion in this leg that had no
    #: mutation of its own — measured 2026-09-02 by deriving every marker the legs
    #: print and subtracting the ones this file reddens: 17 markers, 16 covered.
    export_code: int = 200                   #: -> export[bundle-arrives] when it is not 200
    imported_conventions: int = 12           #: -> export[round-trip] when it differs from the bundle
    #: Whether a dispatched import ever reaches COMPLETED (ADR-215: the POST answers with a run,
    #: and the leg reads it back). False is an import that runs forever.
    import_finishes: bool = True             #: -> export[round-trip-run] when False
    import_runs: dict[str, dict[str, Any]] = {}  # noqa: RUF012
    #: What the bundle carries and what the import reports, for the KNOWLEDGE half.
    #:
    #: Separate knobs from the convention pair because the two halves fail
    #: independently: conventions arrive with the project (ADR-048), knowledge does
    #: not, so an import that takes the default set and drops the entries reports a
    #: perfect convention count and a wrong knowledge one.
    export_knowledge: int = 1                #: -> the bundle's knowledge_entries
    imported_knowledge: int = 1              #: -> export[round-trip-knowledge] when it differs
    #: What `POST /{id}/knowledge` answers. 201 is the live shape (measured
    #: 2026-09-02); anything else makes the leg take its DECLARED skip, which is
    #: the branch that would otherwise let the knowledge assertion pass vacuously.
    knowledge_create_code: int = 201
    #: The PATH rule leg 16j writes before it exports (ADR-148), and the two halves that lost
    #: its globs until 2026-09-23: the bundle encoded the list as an object, so every bundle
    #: carried null, and the import request had no field for it. Separate knobs, because the
    #: halves fail independently and a count sees neither. The tables are records, fresh per
    #: run: the rule the leg created, per project, and what the import wrote into the target.
    path_rule_create_code: int = 201   #: -> the leg's DECLARED skip when not 201
    export_drops_globs: bool = False   #: -> export[bundle-carries-the-globs]
    import_drops_globs: bool = False   #: -> export[round-trip-globs]
    path_rules: dict[str, dict[str, Any]] = {}      # noqa: RUF012
    imported_rules: dict[str, dict[str, Any]] = {}  # noqa: RUF012
    #: Knobs for the knowledge read-back leg (16k), the pair the customer install
    #: lost on 2026-09-07: the write answered 503 in 17 ms and the read answered
    #: 504 after 357 s.
    #:
    #: `knowledge_create_code` above is SHARED with the export leg's seeding — one
    #: route, one arm — so setting it reddens `knowledge-read[write-accepted]` and
    #: makes the export leg take its declared skip, which is what the product would
    #: do too.
    knowledge_read_code: int = 200
    #: What the read reports as the entry's title. Empty means "echo the title the
    #: create was given", which is what the product does; a value overrides it and
    #: reddens `knowledge-read[same-entry]` — a 200 carrying somebody else's entry
    #: is the failure a status check cannot see, and this route answers a MISSING
    #: entry with 200 and an `error` envelope.
    knowledge_read_title: str = ""
    #: -1 means "one binding per anchor the create was given", the product's
    #: contract. A smaller number drops anchors and reddens
    #: `knowledge-read[anchors-answered]`.
    knowledge_read_bindings: int = -1
    #: The obvious WRONG version of the 2026-09-07 fix: stop scanning on the read
    #: path and report every anchor as never evaluated. The write measured them, so
    #: this reddens `knowledge-read[anchors-decided]` — and only that one, because
    #: the binding is still REPORTED.
    knowledge_read_unknown: bool = False
    #: Knobs for what 16k and 16r gained on 2026-09-23. Each is one way the road broke
    #: (or would break), and each must redden its own marker only.
    #:
    #: ADR-133: tags were stored as JSON with `ensure_ascii=True`, so `ретро` was kept as
    #: `р…` and a filter by the word itself matched nothing — on every install, for
    #: as long as tags existed. `True` answers the listing the way that product did.
    knowledge_tag_filter_misses_cyrillic: bool = False  #: -> knowledge-read[tag-finds-its-entry]
    #: ADR-133's signpost: a tag no live entry carries is NAMED in `tags_unmatched`, on a
    #: page other tags filled as well as on an empty one. `True` drops the key the way a
    #: response model that did not declare it would — this hop has eaten four fields so.
    knowledge_tags_unmatched_dropped: bool = False      #: -> knowledge-read[absent-tag-is-named]
    #: ADR-132: the branch lookup carries how long a reading lives, so a refusal can say
    #: when the reading that blocks a write ages out. `True` drops `window_seconds`.
    session_branch_window_dropped: bool = False         #: -> knowledge-read[lookup-names-its-window]
    #: The incremental linker before 2026-09-23 refused every pattern whose STORED verdict
    #: was `no_match`, so an entry written before its file existed was never reached by
    #: that file until the next full analysis. `True` answers the read that way.
    reanalyze_waiting_entry_stays_unlinked: bool = False  #: -> reanalyze[waiting-entry-linked]
    #: KC-2.26: what the knowledge index can do across languages. `multilingual` answers a Russian
    #: question with the English entry, as e5-large does; `monolingual` answers it with nothing — the
    #: measured bge-small cosine (0.482) sits under its bar (0.62); `never-indexed` answers no
    #: question at all, which is what the leg's control exists to tell apart.
    crosslingual_index: str = "multilingual"  #: -> crosslingual[...]
    #: The entries leg 16zh wrote, title -> fqn, kept apart from `seeded_*` so the two legs never
    #: answer with each other's entry.
    crosslingual_entries: dict[str, str] = {}  # noqa: RUF012
    #: Recorded from the create so the read can answer about the entry that was
    #: actually written. Deriving the fixture from the producer rather than
    #: restating it is what keeps `same-entry` and `anchors-answered` from being
    #: satisfied by a fake that invents its own answer.
    seeded_title: str = ""
    seeded_patterns: list[str] = []  # noqa: RUF012
    #: The tags the create was given — the tag filter answers from THESE, not from a
    #: literal of its own, for the same reason as the two records above.
    seeded_tags: list[str] = []  # noqa: RUF012
    #: Files leg 16r reported through `reanalyze-file` while they were on disk: what the
    #: product's incremental linker would have re-linked. A record, not a knob.
    reanalyzed_paths: list[str] = []  # noqa: RUF012
    reanalyze_jobs: set[str] = set()  # noqa: RUF012
    admin_projects: list[dict[str, Any]] = [{"id": "p1", "name": "smoke"}]  # noqa: RUF012
    # Section 16h's own project: what was created, deleted, and which project its line
    # questions went to. Replaced per run, like every recorder here.
    created_projects: list[str] = []  # noqa: RUF012
    deleted_projects: list[str] = []  # noqa: RUF012
    #: ADR-180: a deletion that stops at a step instead of finishing (the project keeps answering).
    deletions_never_finish = False
    review_projects: list[str] = []  # noqa: RUF012
    #: Knobs for the host-jobs section (15d). Each is one way that road breaks, and each must
    #: redden its own marker only.
    suggest_branch_code: int = 200                         #: -> host-jobs[a-worker-took-it]
    suggest_branch_detail: str = ""
    suggest_branch_name: str = "show-release-gate-result"  #: -> host-jobs[the-answer-is-a-name]
    #: Knobs for section 15e (RN-1.0), each reddening its own marker only.
    forge_inventory_complete: bool = True
    host_processes_reachable: bool = True        #: -> host-processes[scraped]
    host_process_down: str = ""                  #: -> host-processes[scraped]
    connection_check_code: int = 200             #: -> connection-check[answered]
    connection_check_detail: str = ""
    connection_check_verdict: str = "answered"   #: -> connection-check[answered]
    connection_check_reason: str = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
        return  # keep pytest output readable

    # -- helpers ---------------------------------------------------------
    def _host_processes(self) -> None:
        """Section 15e. Each row is the route's own `HostProcessView`, so a field the leg reads
        is one the producer declares — a dict typed here would agree with the leg by construction."""
        cls = type(self)
        if not self._authorised():
            self._send(401, {"detail": "Missing Authorization header"})
            return
        if not cls.host_processes_reachable:
            self._send(200, {
                "reachable": False, "processes": [],
                "unreachable_reason": "ConnectError while contacting http://prometheus:9090",
            })
            return
        rows = [
            HostProcessView(
                process=name, instance=f"host.docker.internal:{port}",
                scrape_up=name != cls.host_process_down,
            ).model_dump()
            for name, port in (("agent-job-worker", 9102), ("claude-bridge", 9100))
        ]
        self._send(200, {"reachable": True, "unreachable_reason": "", "processes": rows})

    def _connection_check(self) -> None:
        """Section 15e. 200 is the route's `ConnectionCheckResponse`; a check that could not run is
        a 503 carrying the orchestrator's sentence as `detail` (`grpc_error_to_http_text`)."""
        cls = type(self)
        if not self._authorised():
            self._send(401, {"detail": "Missing Authorization header"})
            return
        if cls.connection_check_code != 200:  # noqa: PLR2004 — the healthy code
            self._send(cls.connection_check_code, {"detail": cls.connection_check_detail})
            return
        answered = cls.connection_check_verdict == "answered"
        self._send(200, ConnectionCheckResponse(
            verdict=cls.connection_check_verdict, reason=cls.connection_check_reason,
            answered_by=["claude-sonnet-5"] if answered else [],
            cli_version="2.1.281 (Claude Code)", seconds=2.4, process="agent-job-worker",
        ).model_dump())

    def _send(self, code: int, payload: dict[str, Any] | None = None) -> None:
        body = json.dumps(payload if payload is not None else {}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
        """A file, not an envelope: the installer and the archive are bytes."""
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _settings_answer(self, project: str) -> dict[str, Any]:
        """`GET /projects/{id}/review-settings`, built by review-service's own producer."""
        stored = type(self).review_settings.get(project)
        blob: dict[str, object] = {"review": dict(stored)} if stored else {}
        return _settings_to_proto(blob, _OFFER).to_pydict(
            casing=_snake_case, include_default_values=True,  # type: ignore[arg-type]
        )

    def _in_force(self, project: str) -> tuple[str, str]:
        """The model and language a run dispatched now would be signed with."""
        answer = self._settings_answer(project)
        return str(answer["model"]), str(answer["language"])

    def _lines_in_force(self) -> tuple[str, str]:
        """The reviewer in force on 16h's project. Its id carries the run's tag after
        `_LINES_PROJECT`, so it is found by that prefix, as every other route here finds it."""
        cls = type(self)
        key = next((p for p in cls.review_settings if _LINES_PROJECT in p), _LINES_PROJECT)
        return self._in_force(key)

    def _names_a_model(self, body: dict[str, Any]) -> bool:
        """The gateway refuses a review body naming a model (ADR-165) — 422, before any run."""
        if "model" not in body or type(self).script.branch_takes_a_model:
            return False
        self._send(422, {"detail": [{
            "type": "extra_forbidden", "loc": ["body", "model"],
            "msg": "Extra inputs are not permitted", "input": body["model"],
        }]})
        return True

    def _host_refs(self) -> list[str]:
        """The branches of the gate's host fixture, listed the way the sweep lists them."""
        host = type(self).lines_host
        if not host:
            return []
        listed = subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["git", "-C", host, "for-each-ref", "--format=%(refname:short)", "refs/heads"],  # noqa: S607
            capture_output=True, text=True, check=False,
        )
        return [name for name in listed.stdout.splitlines() if name]

    def _lines_rows(self) -> list[dict[str, Any]]:
        """The lines project's listing: the lines the analysis left, plus what passes wrote. The active
        line's overlay only once a pass that started after a read on it has run to its end (KR-20)."""
        cls = type(self)
        rows = [*cls.script.lines_branches, *cls.pushed_lines]
        if cls.script.lines_known_before_pass:
            known = {row["name"] for row in rows}
            rows += [_pushed_row(name) for name in self._host_refs() if name not in known]
        if not self._built_after_a_read(REVIEWER_LINE_BRANCH):
            rows = [
                {**row, "overlay": {**(row.get("overlay") or {}), "computed_from": ""}}
                if row.get("name") == REVIEWER_LINE_BRANCH else row
                for row in rows
            ]
        return rows

    def _built_after_a_read(self, line: str) -> bool:
        """KR-20: the line was pushed with its work on it, so it is still at the tip it was first recorded
        at — nobody's work until somebody reads on it, and no pass builds it (KR-19). A read stamps the reader
        and orders the overlay; a pass that STARTED after the read and wrote builds it. A pass that planned
        before the read cannot build what the read ordered."""
        cls = type(self)
        reads = [at for at, name in cls.lines_reads if name == line]
        if not reads or cls.script.lines_pass_outcome != "finished":
            return False
        return any(run["started"] > reads[0] and not run["open"] for run in cls.lines_passes.values())

    def _press_the_lines_pass(self, body: dict[str, Any]) -> None:
        """`POST .../branches/sync` on section 16h's project, as the orchestrator answers it.

        Start-or-join without a run id (USE_EXISTING): the open run if there is one, otherwise a
        NEW run — which is why a button that stopped naming the run it was handed never learns
        how a run that ended between two requests ended. With `follow_run_id`, that run's own
        answer, however it ended (ADR-168).
        """
        cls = type(self)
        script = cls.script
        cls.lines_pass_requests.append(dict(body))
        wanted = str(body.get("follow_run_id") or "")
        if wanted and wanted not in cls.lines_passes:
            self._send(404, {"detail": f"no branch pass {wanted!r} of this project"})
            return
        run = cls.lines_passes.get(wanted) if wanted else next(
            (open_run for open_run in cls.lines_passes.values() if open_run["open"]), None,
        )
        if run is None:
            run = {
                "id": f"lines-pass-{len(cls.lines_passes) + 1}", "open": True,
                "left": script.lines_pass_running_answers, "refs": self._host_refs(),
                "started": time.time(),
            }
            cls.lines_passes[run["id"]] = run
        if script.lines_pass_outcome == "never-finishes" or run["left"] > 0:
            if script.lines_pass_outcome != "never-finishes":
                run["left"] -= 1
                if run["left"] == 0:
                    self._end_the_lines_pass(run)
            self._send(200, _pass_answer(
                still_running=True, repos_synced=0, converged=False,
                content_merges_unchecked=None, run_id=run["id"],
            ))
            return
        if run["open"]:
            self._end_the_lines_pass(run)
        failed = script.lines_pass_outcome == "failed"
        self._send(200, _pass_answer(
            failed=failed, failure=script.lines_pass_failure if failed else "",
            repos_synced=0 if failed else 1, converged=not failed,
            content_merges_unchecked=None if failed else 0, run_id=run["id"],
        ))

    def _end_the_lines_pass(self, run: dict[str, Any]) -> None:
        cls = type(self)
        run["open"] = False
        if cls.script.lines_pass_outcome != "finished":
            return
        known = {row["name"] for row in self._lines_rows()}
        cls.pushed_lines.extend(_pushed_row(name) for name in run["refs"] if name not in known)

    def _answer_a_line_of_the_lines_project(self, path: str) -> None:
        """`review-branch` for a line of section 16h's own project, as the live service answers.

        Measured on the stand 2026-09-23 against the gate's lines fixture: a line the graph
        never saw, the base and a line with no overlay are refused BY VALUE, and the line whose
        overlay the pass built starts a run. Decided from this project's own listing, as the
        service decides it from the graph, so a scenario that changes the listing changes the
        answer with it. The refusals read the same knobs as the smoke's own project, so one
        mutation reddens its marker whichever project the section asked.
        """
        script = type(self).script
        line = unquote(path.split("/branches/", 1)[1].rsplit("/review-branch", 1)[0])
        row = next((r for r in self._lines_rows() if r.get("name") == line), None)
        if row is None:
            not_started = script.ghost_not_started
            reason = f"Council's graph knows no branch {line!r} in this repository"
        elif row.get("is_base"):
            not_started = script.base_not_started
            reason = "this line is the base of its repository: the analysed graph describes it"
        elif not (row.get("overlay") or {}).get("computed_from"):
            not_started, reason = script.fresh_not_started, script.fresh_reason
        else:
            # 16h dispatches under the project's reviewer as it stands — nobody chose one;
            # leg 16y chooses first, and the run under ITS choice is the one whose findings
            # are STORED on the line (ADR-162). The service tells the two apart the same
            # way: the run id folds the reviewer in force (ADR-165).
            real = any(_LINES_PROJECT in p for p in type(self).review_settings)
            if real and script.line_dispatch_refused:
                self._send(200, {
                    "run_id": "", "state": "FAILED", "not_started": "",
                    "unavailable_reason": "the review queue refused the run",
                })
                return
            if real:
                type(self).line_review_models.append(self._lines_in_force()[0])
            self._send(200, {
                "run_id": _LINES_REVIEW_RUN if real else _LINES_RUN, "state": "RUNNING",
                "unavailable_reason": "", "not_started": "",
            })
            return
        self._send(200, {
            "run_id": "", "state": "FAILED", "unavailable_reason": reason,
            "not_started": not_started,
        })

    def _line_is_reviewed(self, path: str) -> bool:
        """Whether leg 16y's real review of 16h's active line has run to completion."""
        cls = type(self)
        return (
            _LINES_PROJECT in path
            and f"/branches/{REVIEWER_LINE_BRANCH}/" in path
            and bool(cls.line_review_models)
            and cls.script.line_review_state == "COMPLETED"
        )

    def _line_findings(self) -> list[dict[str, Any]]:
        """The line's stored findings in the gateway's wire shape (`FindingSchema`, measured
        2026-09-24 on git_test): the planted one on the planted line, and one elsewhere."""
        cls = type(self)
        script = cls.script

        def finding(fp: str, line: int, title: str, severity: str) -> dict[str, Any]:
            marked = fp in cls.line_marks and script.state_shows_mark
            return {
                "rule": "release-gate-probe", "judgement": title, "title": title,
                "places": [{"file_path": REVIEWER_LINE_PATH, "line": line}],
                "comment_form": "INLINE", "severity": severity, "category": "code",
                "suggestion": "", "reasoning": "", "fingerprint": fp, "second_pass": "performed",
                "excerpt": {
                    "start_line": 1, "lines": [{"text": "x", "added": True}] * REVIEWER_LINE_LINE,
                    "focus_first": line, "focus_last": line, "omitted": 0,
                },
                "not_on_a_line_because": "",
                "dismissal": {
                    "fingerprint": fp, "dismissed_by": "user-1",
                    "dismissed_by_name": ADMIN_EMAIL, "dismissed_at": "2026-09-24T12:00:00+00:00",
                    "title": title, "category": "code", "severity": severity,
                    "file_path": REVIEWER_LINE_PATH, "line": line,
                } if marked else None,
            }

        # Written in the language the line's reviewer was told to write in (ADR-165).
        russian = (
            self._lines_in_force()[1] == "ru" and not script.line_written_in_english
        )
        other = "Нет теста для маркера активной линии" if russian else (
            "No test for the active line marker"
        )
        planted = "Маркер релизного гейта попадает в код" if russian else (
            "Release gate marker ships"
        )
        found = [finding(_LINE_OTHER_FP, 1, other, "medium")]
        if script.line_planted_stored:
            found.append(finding(_LINE_PLANTED_FP, REVIEWER_LINE_LINE, planted, "high"))
        return found

    def _line_coverage(self) -> dict[str, Any]:
        """`CoverageSchema` as measured 2026-09-24: a one-file review, covered."""
        return {
            "selected": 1, "reused": 0, "checked": 1, "failed": 0, "waived": 0,
            "verdict": "covered", "reasons": {}, "rate": 1.0,
            "rule_reach": {"with_rules": 1, "without_rules": 0, "unknown": 0,
                           "entity_rules_could_not_bind": 0},
            "unmeasurable_reason": "", "reviewed_sha": "fec9b256" * 5,
            "reviewer_model": self._line_reviewer(),
            "answered_by": self._line_answered_by(),
        }

    def _line_answered_by(self) -> dict[str, int]:
        """Who the endpoint said answered (ADR-166): by default the model that ran — the one
        the review is signed with, since the worker runs exactly that id."""
        answered = type(self).script.line_answered_by
        return {self._line_reviewer(): 1} if answered is None else dict(answered)

    def _line_reviewer(self) -> str:
        """Who signed the line's stored review: the model in force at 16y's dispatch."""
        cls = type(self)
        if cls.script.line_signed_by:
            return cls.script.line_signed_by
        return cls.line_review_models[-1] if cls.line_review_models else _OFFER.default

    def _stored_line_review(self) -> dict[str, Any]:
        return {
            "coverage": self._line_coverage(), "unavailable_reason": "",
            "findings": self._line_findings(), "unmatched_dismissals": [],
        }

    def _line_queue(self) -> dict[str, Any]:
        """The review queue of 16h's project: its reviewed active line, graded by its OPEN
        findings — unless the scenario is the queue that keeps grading a marked one."""
        cls = type(self)
        findings = self._line_findings() if cls.line_review_models else []
        counted = [
            f for f in findings
            if cls.script.queue_counts_marked or f["fingerprint"] not in cls.line_marks
        ]
        rows = [] if not findings else [{
            "repo_id": "repo-lines", "branch": REVIEWER_LINE_BRANCH,
            "coverage": self._line_coverage(), "finding_count": len(counted),
            "by_severity": {
                sev: sum(1 for f in counted if f["severity"] == sev)
                for sev in {f["severity"] for f in counted}
            },
            "updated_at": "2026-09-24T12:00:00+00:00",
            "dismissed_count": 0 if cls.script.queue_counts_marked else sum(
                1 for f in findings if f["fingerprint"] in cls.line_marks
            ),
        }]
        return {"lines": rows, "lines_total": 3, "unavailable_reason": ""}

    def _authorised(self) -> bool:
        """The operator — the admin-role caller every section but the rights leg runs as."""
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def _probe(self) -> bool:
        """The smoke's own non-admin user, the one the rights leg logs in as.

        A second caller is what makes the rights leg testable at all: with one
        token the fake cannot express "the same request, two callers", which is
        the entire assertion.
        """
        return self.headers.get("Authorization") == f"Bearer {PROBE_TOKEN}"

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return {}

    def _jaeger(self, path: str) -> None:
        """Jaeger's query API, in the shape measured on jaegertracing/jaeger:2.20.0 (2026-09-15).

        Measured before it was written here, so the leg's parser is checked against the
        collector's wire rather than against this file's belief about it. A found trace is
        `{"data": [{"traceID", "spans": [{"spanID", "processID"}], "processes": {"p1":
        {"serviceName"}}}]}`; a missing one is HTTP 404 with `"data": null`. Only the fields the
        leg reads are reproduced.
        """
        cls = type(self)
        if cls.tracing_jaeger_down:
            self._send(502, {"message": "nothing answers behind this port"})
            return
        if cls.tracing_jaeger_is_a_web_page:
            # A UI in front of the port answers every path with its index page, and 200.
            self._send_bytes(200, b"<!doctype html><title>AI Council</title>", "text/html")
            return
        if path.startswith("/api/services"):
            self._send(200, {"data": ["api-gateway", "vector-service"], "total": 2, "errors": None})
            return
        trace_id = urlparse(path).path.rsplit("/", 1)[-1]
        carried = {header.split("-")[1] for header in cls.traceparents if header.count("-") == 3}
        if cls.tracing_trace_never_arrives or trace_id not in carried:
            not_found = {"code": 404, "msg": "trace not found"}
            self._send(404, {"data": None, "total": 0, "errors": [not_found]})
            return
        processes: dict[str, Any] = {"p1": {"serviceName": "api-gateway"}}
        spans: list[dict[str, Any]] = [
            {"traceID": trace_id, "spanID": "a1a1a1a1a1a1a1a1", "references": [], "processID": "p1"},
        ]
        if not cls.tracing_stops_at_gateway:
            processes["p2"] = {"serviceName": "vector-service"}
            parent = {"refType": "CHILD_OF", "traceID": trace_id, "spanID": "a1a1a1a1a1a1a1a1"}
            spans.append(
                {"traceID": trace_id, "spanID": "b2b2b2b2b2b2b2b2", "references": [parent], "processID": "p2"},
            )
        found = {"traceID": trace_id, "spans": spans, "processes": processes}
        self._send(200, {"data": [found], "total": 0, "errors": None})

    # -- routes ----------------------------------------------------------
    def _identity_create(self, body: dict[str, Any]) -> None:
        """Leg 16z's create, in the shape the product answers.

        201 with the new rule, and 409 ``{"detail": {"error": "already_exists", "message": …}}``
        for a name already taken: graph-service raises ``ALREADY_EXISTS`` and the gateway's one
        table (``grpc_errors.grpc_error_to_http``, reached through ``graph_json_write``) turns it
        into that body. ``convention_identity`` names how the pre-ADR-141 product broke it instead:

        * ``overwrites``        — the old product exactly: every all-Cyrillic name derived the
                                  identity ``<project>::convention/``, and create was an upsert.
        * ``shares_identity``   — two names land on ONE identity that does carry a tail.
        * ``empty_tail``        — identities stay distinct, but one ends in ``/``.
        * ``accepts_duplicate`` — a taken name is answered 201 and its rule rewritten.
        * ``refuses_but_writes``— a taken name is answered 409, and its rule rewritten anyway.
        """
        cls = type(self)
        table = cls.identity_conventions
        mode = cls.convention_identity
        name = str(body.get("name") or "")
        description = str(body.get("description") or "")
        if mode == "overwrites":
            fqn = "p1::convention/"
        elif mode == "shares_identity":
            fqn = "p1::convention/proverka-geyta"
        elif mode == "empty_tail" and name == IDENTITY_NAME_A:
            fqn = "p1::convention/"
        else:
            fqn = "p1::convention/" + hashlib.sha1(name.encode()).hexdigest()[:10]  # noqa: S324 — an id, not a secret
        taken = next((row for row in table.values() if row["name"] == name), None)
        if taken is not None and mode in ("healthy", "empty_tail", "refuses_but_writes"):
            if mode == "refuses_but_writes":
                taken["description"] = description
            self._send(409, {"detail": {
                "error": "already_exists",
                "message": f"A convention named {name!r} already exists in this project "
                           f"({taken['fqn']}).",
            }})
            return
        if taken is not None and mode == "accepts_duplicate":
            fqn = taken["fqn"]
        table[fqn] = {"fqn": fqn, "name": name, "description": description}
        self._send(201, dict(table[fqn]))

    def _judge_api_key(self) -> None:
        """`claude_wiring.py` asks the gateway about a key with the route its hooks read."""
        refused = type(self).hooks_channel.key_refused
        self._send(401 if refused else 200, {"projects": []})

    def _list_api_keys(self) -> None:
        """Shaped as `ApiKeyListResponse`; a test holds the fields to the gateway's model."""
        keys = [
            {"id": key_id, "name": "council-server-claude", "key_prefix": prefix, "is_active": True}
            for key_id, prefix in type(self).hooks_channel.keys.items()
        ]
        self._send(200, {"keys": keys})

    def _mint_api_key(self) -> None:
        """Shaped as `ApiKeyCreatedResponse`: the raw key is handed over once."""
        channel = type(self).hooks_channel
        key_id = f"key-{len(channel.keys) + 1}"
        raw = f"aic_smoke_{key_id}"
        channel.keys[key_id] = raw[:12]
        self._send(201, {"id": key_id, "name": "council-server-claude", "key_prefix": raw[:12], "raw_key": raw})

    def _machine_row(self, machine_id: str, report: dict[str, Any]) -> dict[str, Any]:
        """A row as the real route answers it: built by the gateway's own response model."""
        body = HookMachineReportBody.model_validate(report)
        return HookMachineResponse(
            machine_id=machine_id, **body.model_dump(), fully_working=not body.problems,
            owner_id="smoke-admin", owner_name="Smoke Admin", owner_email="admin@ai-council.local",
            first_seen_at="2026-11-18T08:00:00+00:00", reported_at="2026-11-18T08:00:00+00:00",
            silent=False, silent_after_hours=72,
        ).model_dump()

    def _machines_route(self, method: str, raw: bytes = b"") -> bool:
        """`/api/v1/profile/machines…` under the reporting key, `/admin/system-health/machines` under
        the admin session (HK-D11). False when the path is not one of them."""
        channel = type(self).hooks_channel
        key = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        if self.path == "/api/v1/admin/system-health/machines" and method == "GET":
            if not self._authorised():
                self._send(401)
                return True
            self._send(200, {"machines": [self._machine_row(i, r) for (_, i), r in channel.machines.items()]})
            return True
        if not self.path.startswith("/api/v1/profile/machines"):
            return False
        if not self._hook_caller_known():
            self._send(401, {"detail": "Invalid or expired API key"})
            return True
        machine_id = self.path.removeprefix("/api/v1/profile/machines").strip("/")
        if method == "PUT":
            channel.machines[(key, machine_id)] = json.loads(raw or b"{}")
            self._send(200, {"machine": self._machine_row(machine_id, channel.machines[(key, machine_id)]),
                             "first_report": True})
        elif method == "DELETE":
            self._send(204 if channel.machines.pop((key, machine_id), None) is not None else 404)
        else:
            mine = [self._machine_row(i, r) for (k, i), r in channel.machines.items() if k == key]
            self._send(200, {"machines": mine})
        return True

    def _hook_route_not_proxied(self) -> bool:
        """Answer as nginx does under `/mcp/hooks/` without its location: the UI's index page."""
        if type(self).hooks_channel.hook_routes_proxied:
            return False
        self._send_bytes(200, b"<!doctype html><title>AI Council</title>", "text/html")
        return True

    def _hook_caller_known(self) -> bool:
        """Whether the hook's credential is a key this fake minted and has not revoked."""
        raw = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        return raw in {f"aic_smoke_{key_id}" for key_id in type(self).hooks_channel.keys}

    def _hook_project(self) -> None:
        """`GET /mcp/hooks/project`, matched by mcp-server's own rules (`project_lookup.lookup`) over the
        project section 11 creates; the three keys are those `route.answer_project_lookup` answers."""
        if self._hook_route_not_proxied():
            return
        if not self._hook_caller_known():
            self._send(401, {"detail": "missing or unknown key"})
            return
        query = parse_qs(urlparse(self.path).query)
        listing = [{"id": "project-smoke-test", "name": "smoke-test", "repository_url": "", "repositories": []}]
        found = project_lookup(listing, query.get("name", [""])[0], query.get("remote", [""])[0])
        if found is None:
            self._send(404, {"detail": "no project visible to this caller matches the directory"})
            return
        self._send(200, {"project_id": found.project_id, "repository": found.repository,
                         "matched_by": found.matched_by})

    def _hook_rules(self, body: dict[str, Any]) -> None:
        """`POST /mcp/hooks/project-rules`, rendered by mcp-server's own renderer (`rules_route`)."""
        if self._hook_route_not_proxied():
            return
        if not self._hook_caller_known():
            self._send(401, {"detail": "missing or unknown key"})
            return
        self._send(200, render_rules_answer(type(self).hooks_channel.rules, body))

    def do_GET(self) -> None:  # noqa: N802 — stdlib naming
        path = self.path
        if self._machines_route("GET"):
            return
        if path.startswith("/mcp/hooks/project?"):
            self._hook_project()
            return
        if path == "/api/v1/projects" and (self.headers.get("Authorization") or "").startswith("Bearer aic_"):
            self._judge_api_key()
            return
        if path == "/api/v1/profile/api-keys":
            self._list_api_keys()
            return
        if path == "/api/v1/admin/system-health/host-processes":
            self._host_processes()
            return
        if path.startswith(("/api/services", "/api/traces/")):
            # Leg 16t points SMOKE_JAEGER_URL back at this stub. Jaeger's query API takes no
            # token, so it is answered before any token is looked at.
            self._jaeger(path)
            return
        if "/semantic-search?" in path:
            if not self._authorised():
                self._send(401, {"detail": "Not authenticated"})
                return
            # Recorded rather than answered from: the Jaeger half builds its trace from this
            # header, so the stub cannot report a trace for a request that carried none.
            type(self).traceparents.append(self.headers.get("traceparent") or "")
            query = parse_qs(urlparse(path).query).get("q", [""])[0]
            self._send(200, {"results": [], "total": 0, "query": query})
            return
        if "/search?" in path:
            # Leg 16r asks one question — "is this class in the graph?" — and the
            # honest stub answers it from the DISK, because that is what the leg
            # changes: it writes a module, expects the class to appear, deletes the
            # module, expects it to go. A stub that answered a constant could not
            # tell the two halves apart, and the leg's whole point is that they
            # differ.
            cls = type(self)
            wanted = parse_qs(urlparse(path).query).get("q", [""])[0]
            if cls.reanalyze_never_appears:
                listed: list[dict[str, Any]] = []
            elif cls.reanalyze_never_disappears:
                listed = [{"name": wanted}]
            else:
                root = Path(cls.reanalyze_root) if cls.reanalyze_root else None
                on_disk = bool(list((root / "inventory").glob("smoke_reanalyze_probe_*.py"))) if root else False
                listed = [{"name": wanted}] if on_disk else []
            self._send(200, {"results": listed})
            return
        if path.startswith("/health/"):
            self._send(200, {"status": "ok"})
        elif path == "/api/v1/auth/setup":
            self._send(200, {"needs_setup": False})
        elif path == "/api/v1/auth/me":
            cls = type(self)
            if self._probe():
                # The knob for "the probe's token is dead". Turning it makes the
                # leg's positive control fail — and every denial below would then
                # be a denial to a dead token, which is not a rights boundary.
                self._send(401 if cls.probe_token_dead else 200,
                           {"email": "test-probe@ai-council.local"})
            else:
                self._send(200 if self._authorised() else 401, {"email": ADMIN_EMAIL})
        elif "/review-runs/" in path:
            # The collection half of the dispatch road. `COMPLETED` immediately:
            # the smoke's material builds no unit, so there is nothing for a run
            # to be busy with, and a fake that lingered in RUNNING would only be
            # testing the leg's poll loop against itself.
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            cls = type(self)
            # THREE runs reach this route, and they must not answer for each other:
            # the supplied-diff road's run carries a report, the branch road's run
            # is where a dispatch-into-a-refusal would show up, and leg 16y's run is
            # a real review whose findings are placed. A collector keyed on nothing
            # would let one leg's scenario silently decide another's.
            if cls.script.reviewer_run_id and path.endswith(cls.script.reviewer_run_id):
                completed = cls.script.reviewer_run_state == "COMPLETED"
                self._send(200, {
                    "state": cls.script.reviewer_run_state,
                    "run_id": cls.script.reviewer_run_id,
                    "result": self._reviewer_run_result() if completed else None,
                    "failure_reason": cls.script.reviewer_failure_reason,
                })
                return
            if path.endswith(_LINES_REVIEW_RUN):
                done = cls.script.line_review_state == "COMPLETED"
                self._send(200, {
                    "state": cls.script.line_review_state,
                    "run_id": _LINES_REVIEW_RUN,
                    "result": None,
                    "failure_reason": "" if done else "the reviewer refused the group",
                })
                return
            if path.endswith(_LINES_RUN):
                cls.lines_run_reads += 1
                self._send(200, {
                    "state": cls.script.lines_run_state,
                    "run_id": _LINES_RUN,
                    "result": None,
                    "failure_reason": cls.script.lines_failure_reason,
                })
                return
            if cls.script.branch_run_id and path.endswith(cls.script.branch_run_id):
                self._send(200, {
                    "state": cls.script.branch_run_state,
                    "run_id": cls.script.branch_run_id,
                    "result": None,
                    "failure_reason": cls.script.branch_failure_reason,
                })
                return
            self._send(200, {
                "state": cls.script.supplied_run_state,
                "run_id": cls.script.supplied_run_id,
                "result": (self._review_run_result()
                           if cls.script.supplied_run_state == "COMPLETED" else None),
                "failure_reason": "",
            })
        elif path.endswith("/review-settings"):
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            self._send(200, self._settings_answer(_project_of(path)))
        elif path == "/api/v1/projects":
            cls = type(self)
            if self._probe():
                self._send(200, {"projects": cls.probe_projects})
            elif self._authorised():
                self._send(200, {"projects": cls.admin_projects})
            else:
                self._send(401, {"projects": []})
        elif "/knowledge-import-runs/" in path:
            cls = type(self)
            run_id = path.rsplit("/", 1)[-1]
            if not self._authorised():
                self._send(401, {"detail": "Not authenticated"})
            elif run_id not in cls.import_runs:
                self._send(200, _import_run("", "UNKNOWN", None))
            elif not cls.import_finishes:
                self._send(200, _import_run(run_id, "RUNNING", None))
            else:
                self._send(200, _import_run(run_id, "COMPLETED", cls.import_runs[run_id]))
        elif path.endswith("/export-knowledge"):
            cls = type(self)
            if self._probe():
                self._send(cls.probe_sees_export, {})
            elif cls.export_code != 200:
                # A refusal carries NO BUNDLE. The first version of this arm sent
                # the full bundle alongside a 503, and `export[names-its-project]`
                # went on passing — a fixture standing in for a component's output
                # has to match that output, and a 503 with a bundle in it is a
                # shape the product cannot produce.
                self._send(cls.export_code, {"detail": "export unavailable"})
            elif self._authorised():
                project = path.split("/projects/", 1)[1].split("/", 1)[0]
                # `export_conventions=0` stands for an export that returns NOTHING, so the
                # path rule goes with the rest; otherwise it rides beside the seeded set.
                rule = cls.path_rules.get(project) if cls.export_conventions else None
                self._send(200, {
                    "format_version": "1.2",
                    "source": {"project_name": cls.export_bundle_name},
                    "exporter": {"mode": "user_export"},
                    "conventions": [
                        {"fqn": f"c{i}", "name": f"seeded-{i}"}
                        for i in range(cls.export_conventions)
                    ] + ([{
                        "fqn": f"{project}::convention/{EXPORT_PATH_RULE_SLUG}",
                        "name": rule["name"], "scope": "path",
                        # The shape every bundle had until 2026-09-23.
                        "path_globs": None if cls.export_drops_globs else rule["path_globs"],
                    }] if rule else []),
                    "knowledge_entries": [
                        {"fqn": f"k{i}", "title": f"entry-{i}"}
                        for i in range(cls.export_knowledge)
                    ],
                })
            else:
                self._send(401, {})
        elif "/knowledge/" in path:
            # The single-entry read — the call that answered 504 after 357 s on the
            # customer install. Without this arm the leg's GET fell through to 404
            # and every assertion after `write-accepted` was decorative.
            cls = type(self)
            if not self._authorised():
                self._send(401, {})
            elif cls.knowledge_read_code != 200:
                # A refusal carries NO ENTRY. Sending the body beside a 503 would
                # let `same-entry` keep passing on a read that never happened — the
                # mistake the export arm above already made once.
                self._send(cls.knowledge_read_code, {"detail": "graph unavailable"})
            else:
                self._send(200, {
                    "fqn": path.split("/knowledge/", 1)[1],
                    "type": "note",
                    "title": cls.knowledge_read_title or cls.seeded_title,
                    "content": "written by the smoke",
                    "format": "markdown",
                    "tags": [],
                    "affected_patterns": list(cls.seeded_patterns),
                    "pattern_bindings": self._bindings(),
                })
        elif urlparse(path).path.endswith("/knowledge-similar"):
            # Leg 16zh. Answers from the entries the leg WROTE, on the scale the knob names: the
            # entry about the bank export is the answer to both questions, the other entry is cut
            # by the bar on either model (0.400 / 0.715 against 0.62 / 0.73, measured 2026-10-08).
            cls = type(self)
            question = parse_qs(urlparse(path).query).get("q", [""])[0]
            russian = any("\u0400" <= ch <= "\u04ff" for ch in question)
            answer = [fqn for title, fqn in cls.crosslingual_entries.items() if "invoice" in title]
            if cls.crosslingual_index == "never-indexed" or (russian and cls.crosslingual_index == "monolingual"):
                answer = []
            monolingual = cls.crosslingual_index == "monolingual"
            self._send(200, {
                "results": [{"fqn": fqn, "score": 0.84} for fqn in answer],
                "total": len(answer),
                "model": "BAAI/bge-small-en-v1.5" if monolingual else "intfloat/multilingual-e5-large",
                "floor": 0.62 if monolingual else 0.73,
            })
        elif urlparse(path).path.endswith("/knowledge"):
            # The listing, asked by leg 16k for a TAG (ADR-133). It answers from the tags
            # the create recorded, so a leg that stopped writing the tag — or asked for a
            # different one — is told "nothing carries it" exactly as the product would.
            cls = type(self)
            if not self._authorised():
                self._send(401, {})
            else:
                raw = parse_qs(urlparse(path).query).get("tags", [""])[0]
                asked = [t.strip() for t in raw.split(",") if t.strip()]
                carried = set(cls.seeded_tags)

                def finds(tag: str) -> bool:
                    if cls.knowledge_tag_filter_misses_cyrillic and not tag.isascii():
                        return False
                    return tag in carried

                entries = [{
                    "fqn": "pid::knowledge/note/seeded",
                    "type": "note",
                    "title": cls.seeded_title,
                    "tags": list(cls.seeded_tags),
                }] if any(finds(t) for t in asked) else []
                page: dict[str, Any] = {
                    "entries": entries, "total": len(entries), "has_more": False,
                }
                missing = [t for t in asked if t not in carried]
                if missing and not cls.knowledge_tags_unmatched_dropped:
                    # The producer's shape (graph-service `_tags_unmatched`), not a
                    # summary of it: the leg reads `tags_unmatched.tags[].tag`.
                    page["tags_unmatched"] = {
                        "tags": [{"tag": t, "near": []} for t in missing],
                        "scripts_absent": [],
                        "common": [],
                    }
                self._send(200, page)
        elif urlparse(path).path.endswith("/session-branch"):
            # The branch lookup (ADR-132), asked by leg 16k for its WINDOW: how long a
            # reading lives, which is what a refusal needs to say when it ends. The value
            # is the gateway's own constant, so this stub cannot drift from it.
            cls = type(self)
            if not self._authorised():
                self._send(401, {})
            else:
                lookup: dict[str, Any] = {
                    "session": "miss", "tree": "not_sent", "tree_source": "",
                    "project": "empty", "readings": [],
                }
                if not cls.session_branch_window_dropped:
                    lookup["window_seconds"] = BRANCH_MEMO_TTL_SECONDS
                self._send(200, {
                    "branch": "", "observed_at": None, "age_seconds": None,
                    "source": "", "candidates": [], "lookup": lookup,
                })
        elif "/conventions/" in path and self._authorised():
            # Leg 16z reads one rule back by the identity its create answered.
            cls = type(self)
            fqn = unquote(path.split("/conventions/", 1)[1])
            row = cls.identity_conventions.get(fqn) or cls.imported_rules.get(fqn)
            if row is None:
                self._send(404, {"detail": {"error": "not_found", "message": "Convention not found"}})
            else:
                self._send(200, dict(row))
        elif "/conventions" in path and self._authorised():
            cls = type(self)
            project = path.split("/projects/", 1)[1].split("/", 1)[0]
            rule = cls.path_rules.get(project) if cls.listed_conventions else None
            self._send(200, {"conventions": [
                {"fqn": f"c{i}", "name": f"seeded-{i}"}
                for i in range(cls.listed_conventions)
            ] + [dict(row) for row in cls.identity_conventions.values()] + (
                [{"fqn": f"{project}::convention/{EXPORT_PATH_RULE_SLUG}", **rule}] if rule else []
            )})
        elif path.startswith("/api/v1/projects/") and "/" not in path[len("/api/v1/projects/"):]:
            # The id is everything after the 17-character prefix. This branch sliced from 18 and
            # echoed ids without their first letter until ADR-180 made a reader compare them.
            pid = path[len("/api/v1/projects/"):]
            # ONE project, two callers — the subject of the rights leg. The real
            # gateway hides a project outside the caller's company behind a 404
            # (existence-hiding) rather than a 403, so that is what is modelled.
            cls = type(self)
            if self._probe():
                self._send(cls.probe_sees_project, {"id": pid})
            elif self._authorised() and pid in cls.deleted_projects:
                if cls.deletions_never_finish:
                    # A deletion that stopped at a step: the project stays and says why.
                    self._send(200, {"id": pid, "name": "smoke", "purge": {
                        "kind": "delete", "requested_at": None, "requested_by": "admin",
                        "error": "Deleting the project's graph data did not finish: graph-service timed out",
                    }})
                else:
                    self._send(404, {"detail": f"Project not found: {pid}"})
            elif self._authorised():
                body: dict[str, Any] = {"id": pid, "name": "smoke"}
                # The gateway hop that has eaten five fields on this service.
                # Modelled as PRESENT by default and droppable by a knob, because
                # the loss is silent: every other key still arrives and the answer
                # is still a 200.
                if not cls.mr_watch_field_dropped:
                    body["mr_watch_enabled_at"] = "2026-09-10T00:00:00+00:00"
                self._send(cls.admin_sees_project, body)
            else:
                self._send(401, {})
        elif path == f"/api/v1/analysis/{_LINES_JOB}":
            # Section 16h's own project. Its own job and its own answer: one reply
            # sequence shared by two analyses would let one scenario decide the other's.
            if not self._authorised():
                self._send(401)
                return
            self._send(200, type(self).script.lines_analysis)
        elif path.startswith("/api/v1/analysis/job-reanalyze-"):
            job_id = path.rsplit("/", 1)[-1]
            if not self._authorised():
                self._send(401)
            elif job_id not in type(self).reanalyze_jobs:
                self._send(404)
            else:
                self._send(200, {**_reply("COMPLETED", 100), "job_id": job_id})
        elif path.startswith("/api/v1/analysis/"):
            if not self._authorised():
                self._send(401)
                return
            cls = type(self)
            reply = cls.script.next_reply(cls.served)
            cls.served += 1
            self._send(200, reply)
        elif path.endswith("/stats"):
            if not self._authorised():
                self._send(401)
                return
            graph = type(self).script.graph
            self._send(200, {
                "total_nodes": graph.nodes,
                "total_edges": graph.edges,
                "nodes_by_type": graph.nodes_by_type,
                "edges_by_type": {},
                "total_loc": 0,
                "major_smells": 0,
            })
        elif path.startswith("/api/v1/projects/") and path.endswith("/analysis-sources"):
            if not self._authorised():
                self._send(401)
                return
            # The shape graph-service answers: the native analyser always, each connected
            # external source as a row of its own.
            rows = [{"source_id": "ai-council", "name": "AI Council", "kind": "native", "finding_count": 3}]
            rows += [
                {"source_id": row["source_id"], "name": row["source_id"], "kind": "external", "finding_count": 0}
                for row in type(self).script.sources
            ]
            self._send(200, {"sources": rows, "total": len(rows)})
        elif "/review-comments?" in path:
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            cls = type(self)
            if cls.script.journal_status in (200, 201):
                self._send(cls.script.journal_status, {"published": []})
                return
            self._send(cls.script.journal_status, {"detail": cls.script.journal_detail})
        elif path.endswith("/review-state") and self._line_is_reviewed(path):
            if not self._authorised():
                self._send(401)
                return
            self._send(200, self._stored_line_review())
        elif path.endswith("/review-queue") and _LINES_PROJECT in path:
            if not self._authorised():
                self._send(401)
                return
            self._send(200, self._line_queue())
        elif "/context-for-path?" in path and _LINES_PROJECT in path:
            # 16h reads on its active line through the hook's road (KR-20) before it waits for the
            # line's overlay — the read is what makes a pass build it (`_built_after_a_read`).
            if not self._authorised():
                self._send(401)
                return
            branch = parse_qs(urlparse(path).query).get("branch", [""])[0]
            type(self).lines_reads.append((time.time(), branch))
            status = type(self).script.lines_read_status
            self._send(status, {"knowledge": [], "conventions": []} if status == 200 else {
                "detail": "graph-service is unavailable",
            })
        elif path.endswith("/review-state"):
            if not self._authorised():
                self._send(401)
                return
            cls = type(self)
            cls.review_projects.append(_project_of(path))
            known = "/branches/smoke-no-such-branch/" not in path
            reason = (
                cls.script.review_known_reason if known
                else cls.script.review_ghost_reason
            )
            # Coverage stays null in BOTH answers on purpose: that is what the
            # live route does, and it is what makes the reason the only
            # discriminator. A fake that varied coverage would let an assertion
            # on coverage pass and hide the collapse this section guards.
            self._send(200, {
                "coverage": None, "unavailable_reason": reason, "findings": [],
            })
        elif path.endswith("/branches") and "/repos/" not in path:
            if not self._authorised():
                self._send(401)
                return
            script = type(self).script
            rows = self._lines_rows() if _LINES_PROJECT in path else script.branches
            self._send(200, {"branches": rows})
        elif path.endswith("/branches/last-sync"):
            if not self._authorised():
                self._send(401)
                return
            cls = type(self)
            if cls.swept:
                self._send(200, {"found": True, "trigger": "manual"})
            else:
                # `found: false` is its own answer, not a row of zeros: a project
                # nobody has swept and a sweep that found nothing are different
                # facts, and the smoke's control depends on telling them apart.
                self._send(200, {"found": False})
        elif "/graph" in path:
            if not self._authorised():
                self._send(401)
                return
            self._send(200, self._graph_payload(path))
        elif "/search" in path:
            # The smoke falls back to search when no level carries an edge. This
            # fake always offers one, so the fallback stays unexercised here and
            # is covered live instead (see AF-302).
            self._send(200 if self._authorised() else 401, {"results": [], "total": 0})
        elif path.endswith("/jobs"):
            self._send(200 if self._authorised() else 401, {"jobs": []})
        elif path == "/api/v1/admin/agent-impediments":
            # The scenario's own rows PLUS whatever this run reported, exactly as
            # state-service merges the two halves. `runs_examined` is untouched by
            # the reports on purpose: a report is not a run, and inflating the
            # denominator with rows that were never a chance to observe a refusal
            # is the defect the nullable column was introduced to end.
            if not self._authorised():
                self._send(401)
                return
            listing = dict(type(self).script.impediments)
            listing["impediments"] = [
                *type(self).written_reports,
                *listing.get("impediments", []),
            ]
            self._send(200, listing)
        # The install one-liner's three fetches (section 16p). Unauthenticated,
        # as they are in the product: nginx serves them, not the gateway.
        elif path == "/install-hooks.sh":
            self._send_bytes(
                200, type(self).hooks_channel.installer_text.encode("utf-8"),
                "text/x-shellscript",
            )
        elif path == "/install-hooks.ps1":
            self._send_bytes(200, type(self).hooks_channel.windows_loader, "text/plain; charset=utf-8")
        elif path == "/agent/ai-council-hooks.tar.gz":
            channel = type(self).hooks_channel
            if channel.archive_code != 200:
                self._send(channel.archive_code, {"detail": "Not Found"})
            else:
                self._send_bytes(200, channel.archive(), "application/gzip")
        elif path == "/agent/ai-council-hooks.tar.gz.sha256":
            self._send_bytes(
                200, (type(self).hooks_channel.digest() + "\n").encode("ascii"), "text/plain",
            )
        else:
            self._send(404, {"detail": "Not Found"})

    def _bindings(self) -> list[dict[str, Any]]:
        """One verdict per anchor the create was given — the product's contract.

        `_link_and_record` (graph-service `domain/knowledge.py`) records a verdict
        for EVERY pattern on all three write paths, so an entry written over HTTP
        can never come back unevaluated. That is why `unknown` here is a mutation
        rather than a scenario: it is not reachable through the product's own API,
        and building one on the live stack took editing Neo4j by hand.
        """
        cls = type(self)
        anchors = list(cls.seeded_patterns)
        if cls.knowledge_read_bindings >= 0:
            anchors = anchors[: cls.knowledge_read_bindings]
        out: list[dict[str, Any]] = []
        for i, pattern in enumerate(anchors):
            unknown = cls.knowledge_read_unknown and i == 0
            if unknown:
                out.append({"pattern": pattern, "matched": -1, "verdict": "unknown"})
            elif self._reached_by_reanalysis(pattern):
                out.append({"pattern": pattern, "matched": 1, "verdict": "linked"})
            else:
                out.append({"pattern": pattern, "matched": 0, "verdict": "no_match"})
        return out

    def _reached_by_reanalysis(self, pattern: str) -> bool:
        """Whether a file leg 16r reported, and which is still on disk, carries this pattern.

        The read path trusts an edge over a stored verdict (`resolve_pattern_bindings`),
        and the incremental linker writes that edge for a file created after the entry —
        unless it refuses the stored `no_match`, which is what the knob reproduces.
        """
        cls = type(self)
        if cls.reanalyze_waiting_entry_stays_unlinked or not cls.reanalyze_root:
            return False
        root = Path(cls.reanalyze_root)
        return any(pattern in rel and (root / rel).is_file() for rel in cls.reanalyzed_paths)

    def _graph_payload(self, path: str) -> dict[str, Any]:
        """The two views the smoke asks for, and the control it asks for third."""
        query = parse_qs(urlparse(path).query)
        start_fqn = (query.get("start_fqn") or [""])[0]
        graph = type(self).script.graph

        def node(fqn: str, name: str) -> dict[str, Any]:
            # An unnamed node is the AF-98 shape: present in the count, useless
            # on the canvas, and indistinguishable from a sparse graph.
            return {
                "id": fqn if graph.ego_named else "",
                "fqn": fqn,
                "label": name if graph.ego_named else "",
                "node_type": "PythonPackage",
                "properties": {},
            }

        if not start_fqn:
            # Whole-project view: one edge, so the smoke has a node to centre on.
            return {
                "start_fqn": "",
                "nodes": [node(_PKG_A, "alpha"), node(_PKG_B, "beta")],
                "edges": [
                    {"source": _PKG_A, "target": _PKG_B, "edge_type": "DEPENDS_ON", "weight": 1},
                ],
            }

        if "zzz-smoke-control" in start_fqn:
            return {
                "start_fqn": "",
                "nodes": [node(_PKG_A, "alpha")][: graph.absent_nodes],
                "edges": [],
            }

        edges = [
            {"source": _PKG_A, "target": _PKG_B, "edge_type": "DEPENDS_ON", "weight": 1},
        ][: graph.ego_edges]
        return {
            "start_fqn": _PKG_A,
            "nodes": [node(_PKG_A, "alpha"), node(_PKG_B, "beta")],
            "edges": edges,
        }

    def _review_run_result(self) -> dict[str, object]:
        """What `GET /review-runs/{id}` reports for the smoke's supplied run.

        **Lives apart from the dispatch on purpose.** Since 2026-09-10 the road
        hands back a handle and the report is COLLECTED, so a fake that answered
        the report from the POST would keep the smoke green over a product that
        no longer behaves that way — which is exactly how this section broke
        without a single test noticing.

        `selected: 0` is the live shape for the material the smoke sends: an
        empty file list builds no unit, so no group is composed and no model is
        asked anything. What must still be declared is that this run's coverage
        is not measurable, which is the whole road.
        """
        cls = type(self)
        return {
            "coverage": {
                "selected": 0, "reused": 0, "checked": 0, "failed": 0,
                "waived": 0, "verdict": cls.script.supplied_verdict,
                "reasons": {}, "rate": None,
                "rule_reach": ({
                    "with_rules": 0, "without_rules": 0, "unknown": 0,
                    "entity_rules_could_not_bind": (
                        cls.script.supplied_reach_unreachable
                    ),
                } if cls.script.supplied_reach_present else None),
                "unmeasurable_reason": cls.script.supplied_reason,
            },
            "findings": [], "grouping": None, "placement": None,
            "stored": False, "degraded": "",
            "hunks_unreadable": "",
            # Block B6's state travels on THIS road too, and a publisher reads it
            # to decide whether a person must confirm each comment. Sent as a
            # whole object so a mutation can drop it — which is what the schema
            # hop does when nobody declares the field.
            "second_pass": ({
                "outcome": cls.script.supplied_pass_outcome,
                "reason": "",
                "dropped_mechanically": 0,
                "dropped_by_model": cls.script.supplied_pass_dropped_by_model,
                "by_ground": {},
                "protected_findings": 0,
            } if cls.script.supplied_pass_present else None),
        }

    def _reviewer_run_result(self) -> dict[str, object]:
        """What `GET /review-runs/{id}` reports for leg 16y's real review.

        The planted place is DERIVED from the hunk the leg sent — the new-side line carrying
        the literal its rule forbids — the way the product places a finding from a verbatim
        quote matched against the hunk. A place typed here would agree with the leg's belief
        about its own hunk, which is exactly the belief a drifted hunk breaks.

        The shapes are the gateway's `ReviewRunResultSchema` / `FindingSchema`: places carry
        `file_path` and `line` and no quote, which is why the leg asserts on a place.
        """
        cls = type(self)
        script = cls.script
        planted: list[tuple[dict[str, object], str]] = []
        first: dict[str, object] = {"file_path": "", "line": 1}
        for hunk in cls.reviewer_diff.get("hunks", []):
            line = int(hunk.get("new_start", 1))
            first = {"file_path": hunk.get("file_path", ""), "line": line}
            for raw in hunk.get("lines", []):
                if str(raw).startswith("-"):
                    continue
                if REVIEWER_PLANTED_TOKEN in str(raw) and script.reviewer_planted_offset is not None:
                    planted.append(({
                        "file_path": hunk.get("file_path", ""),
                        "line": line + script.reviewer_planted_offset,
                    }, str(raw)[1:]))
                line += 1

        def finding(
            rule: str, place: dict[str, object], *, title: str, code: str = "",
        ) -> dict[str, object]:
            # The gateway's `FindingSchema`: a placed finding crosses with the code it was
            # placed on — its quoted line — and a finding without one crosses `excerpt: null`.
            at = int(str(place["line"]))
            return {
                "rule": rule, "judgement": "the change breaks this rule",
                "places": [place], "comment_form": "line",
                "severity": "high", "category": "code", "suggestion": "", "reasoning": "",
                "title": title,
                "excerpt": {
                    "start_line": at, "lines": [{"text": code, "added": True}],
                    "focus_first": at, "focus_last": at, "omitted": 0,
                } if code else None,
            }

        failed = script.reviewer_failed_units
        findings = [finding("Test-driven development", first, title="No test covers the change")]
        findings += [
            finding(
                "Release gate probe: the planted marker never ships", place,
                title=script.reviewer_planted_title,
                code=code if script.reviewer_planted_excerpt else "",
            )
            for place, code in planted
        ]
        if failed:
            # The leg's diff is ONE unit, and a unit that failed produced no judgement at all.
            # Measured live (2026-09-23, a bad model): `checked 0, failed 1`, zero findings. The
            # first version of this arm kept its findings — a shape the product cannot produce —
            # and so hid that the leg reported one cause under two markers.
            findings = []
        return {
            "coverage": {
                "selected": 1, "reused": 0, "checked": 1 - failed, "failed": failed,
                "waived": 0, "verdict": "unmeasurable",
                "reasons": {"the review group timed out": failed} if failed else {},
                "rate": None,
                "rule_reach": {"with_rules": 1, "without_rules": 0, "unknown": 0,
                               "entity_rules_could_not_bind": 0},
                "unmeasurable_reason": "the caller supplied this file list",
                "reviewed_sha": "",
                "reviewer_model": script.reviewer_signed_by or (
                    cls.reviewer_models[-1] if cls.reviewer_models else _OFFER.default
                ),
            },
            "findings": findings, "grouping": None, "placement": None,
            "stored": False, "degraded": "",
            "hunks_unreadable": "",
            "second_pass": {
                "outcome": script.reviewer_pass_outcome, "reason": "",
                "dropped_mechanically": 0, "dropped_by_model": 0,
                "by_ground": {}, "protected_findings": 0,
            },
        }

    def do_POST(self) -> None:  # noqa: N802
        path = self.path
        body = self._read_json()
        if path.startswith("/api/v1/profile/api-keys?"):
            self._mint_api_key()
            return
        if path.startswith("/mcp/hooks/project-rules"):
            self._hook_rules(body)
            return
        if path == "/mcp":
            # 200 with no key at all, as the real server answers `initialize` (measured 2026-11-03).
            code = type(self).hooks_channel.mcp_code
            self._send(code, {"jsonrpc": "2.0", "id": 0, "result": {}} if code == 200 else {"detail": "down"})  # noqa: PLR2004
            return
        if path.endswith("/reanalyze-file"):
            # The caller awaits the job named by the gateway before reading the graph.
            cls = type(self)
            # What the product's incremental linker would re-link: a file the request was
            # TAKEN for while it was on disk (per-file reanalysis -> RebindEntities). Leg
            # 16r's waiting entry is answered from this record, never from a constant, so
            # a leg that stopped reporting the file — or reported it after deleting it —
            # sees the entry stay unlinked, as it would on the stand.
            rel = str(body.get("file_path", ""))
            root = Path(cls.reanalyze_root) if cls.reanalyze_root else None
            taken = cls.reanalyze_accept_code == 202 and cls.reanalyze_accept_status == "accepted"
            job_id = None
            if taken:
                job_id = f"job-reanalyze-{len(cls.reanalyze_jobs) + 1}"
                cls.reanalyze_jobs.add(job_id)
                if rel and root is not None and (root / rel).is_file():
                    cls.reanalyzed_paths.append(rel)
            response = ReanalyzeFileResponse(status=cls.reanalyze_accept_status, job_id=job_id)
            self._send(cls.reanalyze_accept_code, response.model_dump(exclude_none=True))
            return
        if path == "/api/v1/agent-impediments/reports":
            # NOT gated on `_authorised()` beyond the header the smoke already
            # sends: the real route is deliberately open to any authenticated
            # caller, because the agent least likely to hold an admin token is the
            # one most likely to be stuck. A fake that demanded the admin token
            # here would hide a regression that gated the real one.
            cls = type(self)
            report_id = f"rep-{len(cls.written_reports) + 1}"
            cls.written_reports.append({
                "job": body.get("reported_by", ""),
                "source_id": "",
                "subject": body.get("subject", ""),
                "refused_tools": [],
                "started_at_seconds": 1_757_400_000,
                # The knob: everything else about the row survives, only the
                # agent's own account is lost. `could_not` goes with it, because
                # the hop that drops one field of the reported half drops the set.
                "reported_by": (
                    "" if cls.reports_lose_their_author
                    else body.get("reported_by", "")
                ),
                "could_not": (
                    "" if cls.reports_lose_their_author
                    else body.get("could_not", "")
                ),
                "worked_around": body.get("worked_around", ""),
                "would_unblock": body.get("would_unblock", ""),
                "report_id": report_id,
            })
            self._send(201, {"id": report_id})
            return

        if path == "/api/v1/auth/login":
            if body.get("password") == PROBE_PASSWORD:
                cls = type(self)
                if cls.probe_login_fails:
                    # The knob for the leg's DECLARED skip. Without a test on
                    # this branch, a leg that always skipped would look identical
                    # to one that always passed.
                    self._send(401, {"detail": "Invalid email or password"})
                    return
                self._send(200, {
                    "access_token": PROBE_TOKEN,
                    "user": {"email": body.get("email", "")},
                })
                return
            cls = type(self)
            signer = str(body.get("email", "")).lower()
            if cls.sign_in_failure_limit and cls.failed_sign_ins.get(signer, 0) >= cls.sign_in_failure_limit:
                self._send(429, {"detail": "Too many failed sign-in attempts for this account from your "
                                           "address. Try again in 60 s."})
                return
            if body.get("password") != ADMIN_PASSWORD:
                cls.failed_sign_ins[signer] = cls.failed_sign_ins.get(signer, 0) + 1
                self._send(401, {"detail": "Invalid email or password"})
                return
            self._send(200, {
                "access_token": TOKEN,
                "user": {"email": body.get("email", ADMIN_EMAIL)},
            })
        elif path == "/api/v1/admin/users":
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            email = body.get("email", "")
            cls = type(self)
            seen: set[str] = getattr(cls, "_users", set())
            if email in seen:
                self._send(409, {"detail": "email registered"})
                return
            seen.add(email)
            cls._users = seen  # type: ignore[attr-defined]
            self._send(201, {"id": "user-1", "email": email, "name": body.get("name")})
        elif path.endswith("/review-comments-not-a-route"):
            # The leg's control path. It behaves like the fall-through by default;
            # the branch exists so the BROKEN world is expressible — a gateway
            # answering the publish route's shape to every path under the project
            # would satisfy the leg's other assertions with no route behind them.
            self._send(type(self).script.publish_neighbour_status, {"detail": "no such route"})
        elif path.endswith("/dismissals") and _LINES_PROJECT in path:
            # 16y's mark (ADR-162), measured 2026-09-24: 200 with the mark's snapshot, a
            # repeat is 200 again, and a fingerprint the line's review does not raise is 404.
            cls = type(self)
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            if cls.script.dismiss_status != 200:  # noqa: PLR2004 — the healthy code
                self._send(cls.script.dismiss_status, {"detail": {
                    "error": "permission_denied", "message": "marking needs review:dismiss",
                }})
                return
            fp = str(body.get("fingerprint", ""))
            stored = {f["fingerprint"]: f for f in self._line_findings()}
            if fp not in stored:
                self._send(404, {"detail": {"error": "not_found", "message": (
                    f"the current review of {REVIEWER_LINE_BRANCH} raises no finding {fp}"
                )}})
                return
            cls.line_marks.add(fp)
            finding = stored[fp]
            self._send(200, {
                "fingerprint": fp, "dismissed_by": "user-1", "dismissed_by_name": ADMIN_EMAIL,
                "dismissed_at": "2026-09-24T12:00:00+00:00", "title": finding["title"],
                "category": finding["category"], "severity": finding["severity"],
                "file_path": REVIEWER_LINE_PATH, "line": finding["places"][0]["line"],
            })
        elif path.endswith("/review-comments"):
            # Measured against the live gateway before it was written here: an
            # unauthenticated POST is 401 (the auth middleware answers before the
            # router, so a 401 does NOT prove the route exists — that is what the
            # leg's separate neighbour-path control is for), and an entitled call
            # whose merge request does not exist is 409 with a named cause.
            cls = type(self)
            if not self._authorised():
                self._send(cls.script.publish_unauthenticated,
                           {"detail": "Missing Authorization header"})
                return
            if body.get("line_comments"):
                # A LINE comment is judged against the stored review first (ADR-162).
                if cls.script.publish_line_status in (200, 201):
                    self._send(cls.script.publish_line_status, {
                        "provider_note_id": "", "author_username": "smoke",
                        "created_at_seconds": None, "recorded": [],
                        "line_comments": [{
                            "fingerprint": c.get("fingerprint", ""), "state": "posted",
                            "provider_note_id": "note-smoke-line",
                            "published_at_seconds": 1788307200, "reason": "",
                        } for c in body["line_comments"]],
                        "note_state": "", "note_reason": "",
                    })
                    return
                self._send(cls.script.publish_line_status,
                           {"detail": cls.script.publish_line_detail})
                return
            if cls.script.publish_status in (200, 201):
                self._send(cls.script.publish_status, {
                    "provider_note_id": "note-smoke",
                    "author_username": "smoke",
                    "created_at_seconds": 1788307200,
                })
                return
            self._send(cls.script.publish_status,
                       {"detail": cls.script.publish_detail})
        elif path.endswith("/review-branch"):
            # The LINE road. Answers a handle, exactly as `review-supplied-diff`
            # does — the two roads deliberately share the shape so a page need not
            # branch on which button was pressed.
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            cls = type(self)
            if cls.script.branch_status != 200:  # noqa: PLR2004 — the healthy code
                self._send(cls.script.branch_status, {"detail": "no such route"})
                return
            if self._names_a_model(body):
                return
            cls.review_projects.append(_project_of(path))
            if _LINES_PROJECT in path:
                self._answer_a_line_of_the_lines_project(path)
                return
            # Per LINE, as the live service answers: the ADR-146 half of 16h asks
            # about three lines whose answers are known before the call.
            refusals = {
                "/branches/smoke-no-such-branch/review-branch": (
                    cls.script.ghost_not_started,
                    "Council's graph knows no branch 'smoke-no-such-branch' in this repository",
                ),
                "/branches/stable/review-branch": (
                    cls.script.base_not_started,
                    "this line is the base of its repository: the analysed graph describes it",
                ),
                # Slashes kept: the route captures a PATH, and the leg encodes each
                # segment rather than the whole name.
                "/branches/feat/fresh/review-branch": (
                    cls.script.fresh_not_started, cls.script.fresh_reason,
                ),
            }
            for suffix, (not_started, reason) in refusals.items():
                if path.endswith(suffix):
                    self._send(200, {
                        "run_id": "", "state": "FAILED",
                        "unavailable_reason": reason, "not_started": not_started,
                    })
                    return
            self._send(200, {
                "run_id": cls.script.branch_run_id,
                "state": "RUNNING" if cls.script.branch_run_id else "FAILED",
                "unavailable_reason": cls.script.branch_reason,
                # Declared on the live handle since ADR-146; empty exactly when a
                # run was started.
                "not_started": "" if cls.script.branch_run_id else "LINE_NOT_ANALYSED",
            })
        elif path.endswith("/review-supplied-diff"):
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            cls = type(self)
            if self._names_a_model(body):
                return
            # DISPATCHES since 2026-09-10: the road hands back a handle and the
            # answer is collected from `GET /review-runs/{run_id}`. The report
            # the smoke asserts on therefore lives in `_review_run_result`, not
            # here — a fake that still answered with the report would keep the
            # smoke green over a product that no longer behaves that way.
            if body.get("files"):
                # Leg 16y: a real diff. Recorded, because its answer is placed FROM it, and
                # because which model it named is the leg's own claim to check.
                cls.reviewer_diff = body
                # Who the run is under: the project's reviewer when it was dispatched.
                cls.reviewer_models.append(self._in_force(_project_of(path))[0])
                run_id = cls.script.reviewer_run_id
                self._send(200, {
                    "run_id": run_id,
                    "state": "RUNNING" if run_id else "FAILED",
                    "unavailable_reason": (
                        "" if run_id else "the review could not start: no runner is wired"
                    ),
                })
                return
            self._send(200, {
                "run_id": cls.script.supplied_run_id,
                "state": "RUNNING",
                "unavailable_reason": "",
            })
        elif path.endswith("/conventions") and body.get("name") in (IDENTITY_NAME_A, IDENTITY_NAME_B):
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            self._identity_create(body)
        elif path.endswith("/conventions") and body.get("name") == EXPORT_PATH_RULE_NAME:
            # Leg 16j's path rule. A refusal carries no fqn, as the product's does not.
            cls = type(self)
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            if cls.path_rule_create_code != 201:  # noqa: PLR2004 — the healthy code
                self._send(cls.path_rule_create_code, {"detail": "graph unavailable"})
                return
            project = path.split("/projects/", 1)[1].split("/", 1)[0]
            cls.path_rules[project] = {
                "name": str(body.get("name", "")), "scope": str(body.get("scope", "")),
                "path_globs": [str(g) for g in body.get("path_globs") or []],
            }
            self._send(201, {
                "fqn": f"{project}::convention/{EXPORT_PATH_RULE_SLUG}",
                "name": body.get("name", ""), "scope": body.get("scope", ""),
                "path_globs": cls.path_rules[project]["path_globs"],
            })
        elif path.endswith("/conventions"):
            # Leg 16y plants its rule here. The 201 and its keys are MEASURED on the live
            # gateway (2026-09-23, git_test, created and deleted at once): the body is
            # graph-service's own answer, and `fqn` — `<project>::convention/<slug>` — is what
            # the leg deletes on the way out. A refusal carries no fqn, as the product's does not.
            cls = type(self)
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            code = (
                cls.script.line_rule_code if _LINES_PROJECT in path
                else cls.script.reviewer_rule_code
            )
            if code != 201:  # noqa: PLR2004 — the healthy code
                self._send(code, {"detail": "graph unavailable"})
                return
            cls.reviewer_rules.append(body)
            self._send(201, {
                "fqn": "p1::convention/release-gate-probe-the-planted-marker-never-ships",
                "name": body.get("name", ""), "description": body.get("description", ""),
                "severity": body.get("severity", ""), "category": body.get("category", ""),
                "scope": body.get("scope", ""), "audience": body.get("audience", ""),
                "enabled": True, "binding_conditions": None, "author_ids": [], "bound_count": 0,
            })
        elif path.endswith("/knowledge"):
            # The route the leg seeds through. Its 201 is what gives the bundle a
            # knowledge entry to carry — without one the round trip below would be
            # satisfied at 0 == 0 by an import that discards everything.
            cls = type(self)
            if not self._authorised():
                self._send(401, {})
            else:
                # Remember what the caller wrote: the read-back leg (16k) asserts
                # that the read answers about THIS entry and reports THESE anchors,
                # and a fake that made up its own title would satisfy both without
                # the product having carried anything across.
                if cls.knowledge_create_code != 201:
                    # A refusal carries NO FQN — the same shape correction the
                    # export arm above already needed once. Sending one beside a
                    # 500 would make the read-back leg's declared skip
                    # unreachable, and it is a shape the product cannot produce.
                    self._send(cls.knowledge_create_code, {"detail": "graph unavailable"})
                    return
                title = str(body.get("title", ""))
                if title.startswith("smoke crosslingual:"):
                    fqn = f"pid::knowledge/decision/crosslingual-{len(cls.crosslingual_entries)}"
                    cls.crosslingual_entries[title] = fqn
                    self._send(201, {"fqn": fqn})
                    return
                cls.seeded_title = title
                cls.seeded_patterns = list(body.get("affected_patterns") or [])
                cls.seeded_tags = [str(t) for t in body.get("tags") or []]
                self._send(201, {"fqn": "pid::knowledge/note/seeded"})
        elif path.endswith("/import-knowledge"):
            # The response COUNTS what it took. An import that discards its payload
            # reports 0 — which is what makes the round trip assertable at all, on
            # two projects holding identical content.
            cls = type(self)
            target = path.split("/projects/", 1)[1].split("/", 1)[0]
            took = 0
            # `imported_conventions=0` stands for an import that takes NOTHING, the path rule
            # included; otherwise the rule is written at the target's identity for it.
            if self._authorised() and cls.imported_conventions:
                for conv in body.get("conventions") or []:
                    if conv.get("scope") != "path":
                        continue
                    fqn = f"{target}::{str(conv.get('fqn', '')).split('::', 1)[-1]}"
                    cls.imported_rules[fqn] = {
                        "fqn": fqn, "name": conv.get("name", ""), "scope": "path",
                        "path_globs": [] if cls.import_drops_globs else list(conv.get("path_globs") or []),
                    }
                    took += 1
            if not self._authorised():
                self._send(401, {"detail": "Not authenticated"})
                return
            # What the product answers since ADR-215: the RUN it started, not what it did. The
            # result is filed under the run and read back by GET .../knowledge-import-runs/{id}.
            run_id = f"run-{len(cls.import_runs) + 1}"
            cls.import_runs[run_id] = {
                "imported_conventions": cls.imported_conventions + took,
                "imported_knowledge": cls.imported_knowledge,
                "renamed_conventions": 0,
                "adopted_conventions": cls.imported_conventions,
            }
            self._send(202, _import_run(run_id, "RUNNING", None))
        elif path == "/api/v1/admin/system-health/forge-destinations":
            self._send(200, {"complete": type(self).forge_inventory_complete})
        elif path == "/api/v1/admin/system-health/connection-check":
            self._connection_check()
        elif path == "/api/v1/tasks/suggest-branch-name":
            # Section 15d. Both shapes are read off the producer, not typed from belief: 200 is
            # the route's `SuggestBranchNameResponse`, and an UNAVAILABLE from the orchestrator is
            # a 503 carrying `exc.message` as `detail` (`routes/tasks.py::_translate_grpc_error`).
            cls = type(self)
            if not self._authorised():
                self._send(401, {"detail": "Missing Authorization header"})
                return
            if cls.suggest_branch_code != 200:  # noqa: PLR2004 — the healthy code
                self._send(cls.suggest_branch_code, {"detail": cls.suggest_branch_detail})
                return
            self._send(200, {"branch_name": cls.suggest_branch_name})
        elif path == "/api/v1/projects":
            type(self).created_projects.append(str(body.get("name", "")))
            self._send(
                201 if self._authorised() else 401,
                {"id": f"project-{body.get('name', 'x')}"},
            )
        elif path == "/api/v1/analysis":
            lines = str(body.get("project_id", "")).startswith(_LINES_PROJECT)
            self._send(
                202 if self._authorised() else 401,
                {"job_id": _LINES_JOB if lines else "job-1"},
            )
        elif path.endswith("/branches/sync"):
            if not self._authorised():
                self._send(401)
                return
            if _LINES_PROJECT in path:
                self._press_the_lines_pass(body)
                return
            type(self).swept = True
            failed = type(self).script.own_pass_failed
            self._send(200, _pass_answer(
                repos_synced=0, nothing_to_sweep=True, run_id="own-pass-1",
                failed=failed, failure=type(self).script.lines_pass_failure if failed else "",
            ))
        elif path == "/api/v1/query":
            # Both keys, because the route declares both (ADR-072: the answer is retrieved
            # evidence and `sources` is the followable half of it). A stub that returns less
            # than the real schema makes the smoke pass against a shape production cannot send.
            self._send(
                200 if self._authorised() else 401,
                {"answer": "stub evidence", "sources": []},
            )
        else:
            self._send(404, {"detail": "Not Found"})

    def do_PUT(self) -> None:  # noqa: N802
        """The stub had no PUT at all, so BaseHTTPRequestHandler answered 501.

        That was invisible while the leg ignored the status (`-o /dev/null`,
        `|| true`); now that a non-2xx PUT skips the leg — because a failed write
        must not arm a cleanup that deletes — the missing verb surfaces as the leg
        refusing to run. Modelling the real route is the fix; making the leg
        tolerant again would restore the defect this test exists to catch.
        """
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self._machines_route("PUT", raw):
            return
        if self.path.endswith("/review-settings"):
            self._choose_reviewer(raw)
            return
        if self.path.endswith("/mr-watch"):
            cls = type(self)
            if not self._authorised():
                self._send(401)
                return
            # `enabled` DERIVED from the stamp, as the real route derives it —
            # a fake that echoed the request would make the leg's off-assertion
            # unable to fail, which is the shape this file exists to forbid.
            wants_on = b'"enabled":true' in raw.replace(b" ", b"")
            stamp = "2026-09-10T00:00:00+00:00"
            if wants_on:
                if cls.mr_watch_says_no:
                    self._send(200, {"enabled": False, "enabled_at": None})
                elif cls.mr_watch_stamp_missing:
                    self._send(200, {"enabled": True, "enabled_at": None})
                else:
                    self._send(200, {"enabled": True, "enabled_at": stamp})
                return
            if cls.mr_watch_off_keeps_stamp:
                self._send(200, {"enabled": True, "enabled_at": stamp})
            else:
                self._send(200, {"enabled": False, "enabled_at": None})
            return
        self._send(404)

    def _choose_reviewer(self, raw: bytes) -> None:
        """`PUT /projects/{id}/review-settings` (ADR-165): refused by the product's own rule
        (`checked`), stored, and answered as the producer answers the stored choice."""
        cls = type(self)
        if not self._authorised():
            self._send(401)
            return
        project = _project_of(self.path)
        body = json.loads(raw or b"{}")
        if _LINES_PROJECT in project and cls.lines_run_reads_before_choice < 0:
            cls.lines_run_reads_before_choice = cls.lines_run_reads
        cls.settings_writes.append((project, dict(body)))
        if cls.script.review_settings_code != 200:  # noqa: PLR2004 — the healthy code
            self._send(cls.script.review_settings_code,
                       {"detail": "state-service could not store the project's settings"})
            return
        try:
            chosen = checked(
                model=body.get("model"), language=body.get("language"), offer=_OFFER,
            )
        except UnusableReviewSettingsError as exc:
            self._send(400, {"detail": str(exc)})
            return
        cls.review_settings[project] = {"model": chosen.model, "language": chosen.language}
        self._send(200, self._settings_answer(project))

    def do_DELETE(self) -> None:  # noqa: N802
        if self._machines_route("DELETE"):
            return
        if self.path.startswith("/api/v1/profile/api-keys/"):
            channel = type(self).hooks_channel
            key_id = self.path.rsplit("/", 1)[1]
            channel.keys.pop(key_id, None)
            channel.revoked.append(key_id)
            self._send(200, {"detail": "API key revoked"})
            return
        if "/dismissals/" in self.path and _LINES_PROJECT in self.path:
            # 16y's restore (ADR-162), measured 2026-09-24: `{"removed": 1}`, then 0 on a repeat.
            cls = type(self)
            if not self._authorised():
                self._send(401)
                return
            if cls.script.restore_status != 200:  # noqa: PLR2004 — the healthy code
                self._send(cls.script.restore_status, {"detail": {
                    "error": "unavailable", "message": "the graph could not be written",
                }})
                return
            fp = unquote(self.path.rsplit("/dismissals/", 1)[1])
            removed = 1 if fp in cls.line_marks else 0
            if not cls.script.restore_keeps_mark:
                cls.line_marks.discard(fp)
            self._send(200, {"removed": removed})
            return
        if self.path.startswith("/api/v1/admin/agent-impediments/reports/"):
            if not self._authorised():
                self._send(401)
                return
            cls = type(self)
            report_id = self.path.rsplit("/", 1)[-1]
            before = len(cls.written_reports)
            if not cls.dismissal_is_a_noop:
                cls.written_reports = [
                    r for r in cls.written_reports if r.get("report_id") != report_id
                ]
            # The doer's own verdict, not the caller's assumption: `false` means
            # nothing carried that id, which is a fact about an already-tidy page
            # rather than an error.
            self._send(200, {"dismissed": len(cls.written_reports) < before})
            return
        identity = unquote(self.path.rsplit("/conventions/", 1)[-1])
        if "/conventions/" in self.path and self._authorised() and identity in type(
            self,
        ).identity_conventions:
            # Leg 16z's cleanup: soft, as the product's is — the rule stays in the table (and in
            # the admin listing) marked deleted.
            type(self).identity_conventions[identity]["deleted"] = True
            self._send(200, {
                "fqn": identity, "deleted": True, "hard_deleted": False,
                "already_deleted": False, "restorable": True,
            })
            return
        if "/conventions/" in self.path and self._authorised():
            # Leg 16y's cleanup. MEASURED live (2026-09-23): 200 with the doer's own verdict,
            # and the delete is SOFT (`restorable: true`). Recorded, so a test can hold the
            # leg to removing what it planted rather than to saying it did.
            cls = type(self)
            cls.reviewer_rules_deleted.append(self.path)
            self._send(200, {
                "fqn": self.path.rsplit("/conventions/", 1)[1], "deleted": True,
                "hard_deleted": False, "already_deleted": False, "restorable": True,
            })
            return
        if self.path.startswith("/api/v1/projects/") and self._authorised():
            # ADR-180, measured shape: 202 with what was started; the project answers 404 once the
            # background deletion is done — at once here, unless a scenario says it never ends.
            pid = self.path.rsplit("/", 1)[-1]
            type(self).deleted_projects.append(pid)
            self._send(202, {
                "kind": "delete", "workflow_id": f"project-purge-delete-{pid}", "started": True,
            })
        else:
            self._send(401)

    def do_PATCH(self) -> None:  # noqa: N802
        self._read_json()
        if self.path.startswith("/api/v1/admin/users/") and self._authorised():
            self._send(200, {"id": "user-1", "is_active": False})
        else:
            self._send(401)


def _git_refs(repo: Path) -> list[str]:
    listed = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["git", "-C", str(repo), "for-each-ref", "--format=%(refname:short)", "refs/heads"],  # noqa: S607
        capture_output=True, text=True, check=True,
    )
    return listed.stdout.split()


def _lines_host_fixture() -> Path:
    """The host side of the lines fixture: one commit on `main`, as `run-tests.sh` makes it.

    Only the base is here. The lines the ANALYSIS recorded are the stub's listing; what this
    repository adds is what the gate pushes after the analysis — the one input a pass must bring.
    """
    repo = Path(tempfile.mkdtemp(prefix="smoke-lines-host-"))
    ident = ["-c", "user.email=smoke@ai-council.local", "-c", "user.name=AI Council smoke"]
    (repo / "README.md").write_text("lines fixture\n", encoding="utf-8")
    for argv in (
        ["init", "-q", "-b", "main"],
        ["add", "-A"],
        [*ident, "commit", "-q", "-m", "smoke fixture"],
    ):
        subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)  # noqa: S603, S607
    return repo


def _import_run(run_id: str, state: str, result: dict[str, Any] | None) -> dict[str, Any]:
    """A run as `GET .../knowledge-import-runs/{id}` answers it — the gateway's
    `KnowledgeImportRunSchema`, so the stand-in cannot carry a shape the product cannot send."""
    return {
        "run_id": run_id, "state": state, "kind": "import", "phase": "done" if result else "importing",
        "entries_done": 0, "entries_total": 0, "result": result, "copy": None, "failure_reason": "",
    }


def _run_smoke(
    script: AnalysisScript,
    timeout_s: int = 3,
    *,
    workspace_leg: bool = False,
    isolation_leg: bool = False,
    rights_leg: bool = True,
    publish_leg: bool = True,
    probe_login_fails: bool = False,
    sign_in_failure_limit: int = 10,
    probe_token_dead: bool = False,
    probe_sees_project: int = 404,
    admin_sees_project: int = 200,
    probe_projects: list[dict[str, Any]] | None = None,
    admin_projects: list[dict[str, Any]] | None = None,
    export_leg: bool = True,
    export_bundle_name: str = "smoke-test",
    export_conventions: int = 12,
    listed_conventions: int = 12,
    probe_sees_export: int = 404,
    export_code: int = 200,
    imported_conventions: int = 12,
    import_finishes: bool = True,
    export_knowledge: int = 1,
    imported_knowledge: int = 1,
    knowledge_create_code: int = 201,
    path_rule_create_code: int = 201,
    export_drops_globs: bool = False,
    import_drops_globs: bool = False,
    knowledge_read_leg: bool = True,
    knowledge_read_code: int = 200,
    knowledge_read_title: str = "",
    knowledge_read_bindings: int = -1,
    knowledge_read_unknown: bool = False,
    knowledge_tag_filter_misses_cyrillic: bool = False,
    knowledge_tags_unmatched_dropped: bool = False,
    session_branch_window_dropped: bool = False,
    crosslingual_leg: bool = True,
    crosslingual_index: str = "multilingual",
    reanalyze_waiting_entry_stays_unlinked: bool = False,
    reports_lose_their_author: bool = False,
    dismissal_is_a_noop: bool = False,
    mr_watch_says_no: bool = False,
    mr_watch_stamp_missing: bool = False,
    mr_watch_field_dropped: bool = False,
    mr_watch_off_keeps_stamp: bool = False,
    hooks_leg: bool = False,
    hooks: HooksChannel | None = None,
    reanalyze_leg: bool = False,
    reanalyze_root: Path | None = None,
    reanalyze_accept_code: int = 202,
    reanalyze_accept_status: str = "accepted",
    reanalyze_never_appears: bool = False,
    reanalyze_never_disappears: bool = False,
    tracing_leg: bool = False,
    tracing_jaeger_down: bool = False,
    tracing_jaeger_is_a_web_page: bool = False,
    tracing_trace_never_arrives: bool = False,
    tracing_stops_at_gateway: bool = False,
    suggest_branch_code: int = 200,
    suggest_branch_detail: str = "",
    suggest_branch_name: str = "show-release-gate-result",
    forge_inventory_complete: bool = True,
    host_processes_reachable: bool = True,
    host_process_down: str = "",
    connection_check_code: int = 200,
    connection_check_detail: str = "",
    connection_check_verdict: str = "answered",
    connection_check_reason: str = "",
    reviewer_leg: bool = False,
    reviewer_model: str | None = None,
    reviewer_language: str | None = None,
    reviewer_out: dict[str, Any] | None = None,
    convention_identity_leg: bool = True,
    convention_identity: str = "healthy",
    identity_out: dict[str, dict[str, Any]] | None = None,
    review_lines: bool = False,
    review_lines_fixture: bool | None = None,
    review_lines_host: bool | None = None,
    new_line_push: bool = True,
    review_lines_out: dict[str, Any] | None = None,
    deletions_never_finish: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Serve the scripted API and run the REAL smoke script against it.

    ``workspace_leg`` exists for exactly one test — the one that proves the leg
    is ON by default. Everywhere else it stays off; see the env note below.
    """
    # The switch and the fixture are separate facts: `run-tests.sh e2e` exports the fixture's path
    # whatever the switch says, and the switch exists for exactly that case. Unnamed, the fixture
    # follows the switch.
    lines_fixture = review_lines if review_lines_fixture is None else review_lines_fixture
    # The HOST side of that fixture: a real git repository, because section 16h pushes a line into
    # it with git and the stub's pass lists its refs the way the sweep lists a local repository's.
    # Follows the fixture unless a scenario says otherwise.
    lines_host = _lines_host_fixture() if (
        lines_fixture if review_lines_host is None else review_lines_host
    ) else None
    handler = type(
        "_Handler",
        (_FakeCouncil,),
        {
            "script": script,
            "served": 0,
            "swept": False,
            # Leg 16r. Fresh per run for the reason its neighbours are: a knob left
            # set by an earlier scenario would vouch for a run that never met it.
            "reanalyze_root": str(reanalyze_root) if reanalyze_root else "",
            "reanalyze_accept_code": reanalyze_accept_code,
            "reanalyze_accept_status": reanalyze_accept_status,
            "reanalyze_never_appears": reanalyze_never_appears,
            "reanalyze_never_disappears": reanalyze_never_disappears,
            # Leg 16t, fresh per run for the same reason: a header recorded by an earlier
            # scenario would let this run's trace be found without this run sending one.
            "traceparents": [],
            "tracing_jaeger_down": tracing_jaeger_down,
            "tracing_jaeger_is_a_web_page": tracing_jaeger_is_a_web_page,
            "tracing_trace_never_arrives": tracing_trace_never_arrives,
            "tracing_stops_at_gateway": tracing_stops_at_gateway,
            # Section 15d, fresh per run like every knob here.
            "suggest_branch_code": suggest_branch_code,
            "suggest_branch_detail": suggest_branch_detail,
            "suggest_branch_name": suggest_branch_name,
            # Section 15e, fresh per run like every knob here.
            "forge_inventory_complete": forge_inventory_complete,
            "host_processes_reachable": host_processes_reachable,
            "host_process_down": host_process_down,
            "connection_check_code": connection_check_code,
            "connection_check_detail": connection_check_detail,
            "connection_check_verdict": connection_check_verdict,
            "connection_check_reason": connection_check_reason,
            # Leg 16y, fresh per run: a diff, a rule or a deletion recorded by an earlier
            # scenario would vouch for a run that never sent one.
            "reviewer_diff": {},
            # 16y's line half, fresh per run: a model or a mark left by an earlier scenario
            # would vouch for a review or a mark this run never made.
            "line_review_models": [],
            "line_marks": set(),
            "reviewer_models": [],
            # ADR-165, fresh per run: a reviewer chosen by an earlier scenario would sign this
            # run's reviews without this run having chosen anything.
            "review_settings": {},
            "settings_writes": [],
            "lines_run_reads": 0,
            "lines_run_reads_before_choice": -1,
            # Section 16h's branch pass, fresh per run, and the host fixture it reads.
            "lines_passes": {},
            "lines_pass_requests": [],
            "pushed_lines": [],
            "lines_reads": [],
            "lines_host": str(lines_host) if lines_host else "",
            "reviewer_rules": [],
            "reviewer_rules_deleted": [],
            # Leg 16z, fresh per run: a rule created by an earlier scenario would answer this
            # run's listing and read-back without this run having created anything.
            "convention_identity": convention_identity,
            "identity_conventions": {},
            # Fresh per run: a knob left set by an earlier scenario would vouch
            # for a run that never exercised it.
            "probe_login_fails": probe_login_fails,
            "sign_in_failure_limit": sign_in_failure_limit,
            "failed_sign_ins": {},
            "probe_token_dead": probe_token_dead,
            "probe_sees_project": probe_sees_project,
            "admin_sees_project": admin_sees_project,
            "probe_projects": [] if probe_projects is None else probe_projects,
            "export_bundle_name": export_bundle_name,
            "export_conventions": export_conventions,
            "listed_conventions": listed_conventions,
            "probe_sees_export": probe_sees_export,
            "export_code": export_code,
            "imported_conventions": imported_conventions,
            "import_finishes": import_finishes,
            # Fresh per run: a run filed by an earlier scenario would answer for this one.
            "import_runs": {},
            "export_knowledge": export_knowledge,
            "imported_knowledge": imported_knowledge,
            "knowledge_create_code": knowledge_create_code,
            # Leg 16j's path rule, fresh per run: a rule recorded by an earlier scenario would be
            # exported and imported by this one without this run having written anything.
            "path_rule_create_code": path_rule_create_code,
            "export_drops_globs": export_drops_globs,
            "import_drops_globs": import_drops_globs,
            "path_rules": {},
            "imported_rules": {},
            "knowledge_read_code": knowledge_read_code,
            "knowledge_read_title": knowledge_read_title,
            "knowledge_read_bindings": knowledge_read_bindings,
            "knowledge_read_unknown": knowledge_read_unknown,
            "knowledge_tag_filter_misses_cyrillic": knowledge_tag_filter_misses_cyrillic,
            "knowledge_tags_unmatched_dropped": knowledge_tags_unmatched_dropped,
            "session_branch_window_dropped": session_branch_window_dropped,
            "reanalyze_waiting_entry_stays_unlinked": reanalyze_waiting_entry_stays_unlinked,
            "reports_lose_their_author": reports_lose_their_author,
            "dismissal_is_a_noop": dismissal_is_a_noop,
            "mr_watch_says_no": mr_watch_says_no,
            "mr_watch_stamp_missing": mr_watch_stamp_missing,
            "mr_watch_field_dropped": mr_watch_field_dropped,
            "mr_watch_off_keeps_stamp": mr_watch_off_keeps_stamp,
            # Fresh per run: an archive built by an earlier scenario would carry
            # that scenario's mutation into this one.
            "hooks_channel": hooks if hooks is not None else HooksChannel(),
            # Fresh per run: a report
            # written by an earlier scenario would satisfy this run's read-back
            # without this run having written anything.
            "written_reports": [],
            # Fresh per run, like the knobs: a title recorded by an earlier
            # scenario would let a read pass that this run never wrote for.
            "seeded_title": "",
            "seeded_patterns": [],
            "crosslingual_index": crosslingual_index,
            # Fresh per run, like `seeded_title`: entries an earlier scenario wrote would answer
            # a question this run never wrote the entry for.
            "crosslingual_entries": {},
            "seeded_tags": [],
            "reanalyzed_paths": [],
            "reanalyze_jobs": set(),
            # Section 16h's own project, fresh per run: a project created, asked about or
            # deleted by an earlier scenario would vouch for a run that never did it.
            "created_projects": [],
            "deleted_projects": [],
            "deletions_never_finish": deletions_never_finish,
            "review_projects": [],
            "admin_projects": (
                [{"id": "p1", "name": "smoke"}] if admin_projects is None else admin_projects
            ),
        },
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    env = {
        **os.environ,
        # An explicit repo path keeps the run free of docker: only run-tests.sh
        # resolves a fixture, and this test drives the script directly.
        "SMOKE_REPO_PATH": "/projects/does-not-matter-here",
        "SMOKE_ANALYSIS_TIMEOUT": str(timeout_s),
        # The stand-in finishes an import on its first read; two seconds bound the one that never does.
        "SMOKE_IMPORT_TIMEOUT": "2",
        # ADR-180: the cleanup waits for each deletion to finish. The fake finishes at once; a
        # scenario whose deletion never finishes must not sit out the live gate's five minutes.
        "SMOKE_PURGE_TIMEOUT": "2",
        "SMOKE_PURGE_POLL": "0.2",
        "SMOKE_POLL_INTERVAL": "0",
        "SMOKE_ADMIN_EMAIL": ADMIN_EMAIL,
        "SMOKE_ADMIN_PASSWORD": ADMIN_PASSWORD,
        # This harness is a stub HTTP API. The workspace leg needs a real
        # Council behind it — an agent-gateway to dial, a task lifecycle to
        # drive — so it is switched off here rather than left to fail and add a
        # warning to every scenario below, where the counts are the assertion.
        "SMOKE_WORKSPACE_LEG": "1" if workspace_leg else "0",
        # …and the isolation leg, which wants docker: left on, every scenario
        # below would spend a few seconds starting containers, and the counts
        # ARE the assertion in this file. One test turns it on deliberately.
        "SMOKE_ISOLATION_LEG": "1" if isolation_leg else "0",
        # The rights leg needs nothing but this stub — two callers and four
        # routes — so unlike its neighbours it runs by DEFAULT here. A leg that
        # were switched off in every scenario would be tested by nothing.
        "SMOKE_RIGHTS_LEG": "1" if rights_leg else "0",
        # The publish leg needs only this stub — one route and one neighbour —
        # so it runs by DEFAULT here, for the reason its neighbour states: a leg
        # switched off in every scenario is tested by nothing.
        "SMOKE_PUBLISH_LEG": "1" if publish_leg else "0",
        # Like the rights leg, this one needs nothing but the stub, so it runs by
        # default here — a leg switched off in every scenario is tested by nothing.
        "SMOKE_EXPORT_LEG": "1" if export_leg else "0",
        # Same again: two routes on this stub and nothing else, so it runs by
        # default here — a leg switched off in every scenario is tested by nothing.
        "SMOKE_KNOWLEDGE_READ_LEG": "1" if knowledge_read_leg else "0",
        # …and the cross-language leg (16zh): two creates and a few questions on this stub.
        "SMOKE_CROSSLINGUAL_LEG": "1" if crosslingual_leg else "0",
        # The stub indexes at once; one retry is enough to exercise the poll without sitting it out.
        "SMOKE_CROSSLINGUAL_TRIES": "2",
        # The schema entry leg (16zk) reads the knowledge base of the project that holds the schema,
        # which this stub does not have; it is driven, red and green, by its own module
        # (test_the_schema_entry_leg_sees_a_property_the_entry_does_not_declare.py).
        "SMOKE_SCHEMA_ENTRY_LEG": "0",
        # The fast-forward leg (16zl) builds a repository and runs branch passes this stub does not
        # answer; it is driven, red and green, by its own module
        # (test_the_fast_forward_leg_sees_a_merge_the_product_does_not.py).
        "SMOKE_FAST_FORWARD_LEG": "0",
        # The branch-writes leg (16zze) likewise builds its own repository and is driven by its own
        # module (test_the_branch_writes_leg_sees_a_write_the_product_lets_through.py).
        "SMOKE_BRANCH_WRITES_LEG": "0",
        # …and the commit-reads leg (16zzl): its own repository, three branch passes and a rebase
        # (test_the_commit_reads_leg_sees_knowledge_its_commit_does_not_hold.py).
        "SMOKE_COMMIT_READS_LEG": "0",
        "SMOKE_REVISION_WRITES_LEG": "0",
        # The defect register leg (16zzm) calls MCP tools this stub does not serve; it is driven, red
        # and green, by its own module (test_the_defect_register_leg_sees_its_own_defect.py).
        "SMOKE_DEFECT_REGISTER_LEG": "0",
        # The origin-line leg (16zzp) builds its own repository and opens MCP sessions this stub does
        # not serve (test_the_origin_line_leg_sees_a_write_placed_by_a_guess.py).
        "SMOKE_ORIGIN_LINE_LEG": "0",
        # …and the convention identity leg (16z): three creates, a listing, a read and two deletes,
        # all answered by this stub — so it runs by default for the same reason.
        "SMOKE_CONVENTION_IDENTITY_LEG": "1" if convention_identity_leg else "0",
        # …and the hooks install leg (16p): two real installs into a throwaway
        # HOME, each running the real `claude mcp add`, about five seconds a run.
        # Left on, every scenario in this file would pay that; the scenarios of
        # its own class turn it on deliberately. The artefacts come from this
        # stub — SMOKE_UI_URL points the leg at it, as the UI origin would.
        "SMOKE_HOOKS_INSTALL_LEG": "1" if hooks_leg else "0",
        "SMOKE_UI_URL": base,
        # …and the Codex leg (16zq), which needs real `codex`, a key this stub cannot mint and a
        # stand that records sessions. Its judgement is mutated on recorded evidence in
        # test_the_codex_leg_sees_its_own_defect.py.
        "SMOKE_CODEX_LEG": "0",
        # …and the Qwen Code leg (16zr) for the same reasons: real `qwen` and a minted key; its own
        # gate is test_the_qwen_leg_sees_its_own_defect.py.
        "SMOKE_QWEN_LEG": "0",
        # …and the Grok Build leg (16zs): real `grok` and a minted key; its own gate is
        # test_the_grok_leg_sees_its_own_defect.py.
        "SMOKE_GROK_LEG": "0",
        # …and the Hermes Agent leg (16zt), for the same reasons; its gate is
        # test_the_hermes_leg_sees_its_own_defect.py.
        "SMOKE_HERMES_LEG": "0",
        # …and the pi, oh-my-pi and opencode legs (16zu, 16zv, 16zw), for the same reasons; their gate
        # is test_the_plugin_legs_see_their_own_defect.py.
        "SMOKE_PI_LEG": "0",
        "SMOKE_OMP_LEG": "0",
        "SMOKE_OPENCODE_LEG": "0",
        # …and the Antigravity CLI leg (16zx), for the same reasons; its gate is
        # test_the_antigravity_leg_sees_its_own_defect.py.
        "SMOKE_AGY_LEG": "0",
        # …and the Gemini CLI leg (16zy); its gate is test_the_gemini_cli_leg_sees_its_own_defect.py.
        "SMOKE_GEMINI_LEG": "0",
        # …and the Crush leg (16zz); its gate is test_the_crush_leg_sees_its_own_defect.py.
        "SMOKE_CRUSH_LEG": "0",
        # …and the DeepSeek Harness leg (16zza); its gate is test_the_dsh_leg_sees_its_own_defect.py.
        "SMOKE_DSH_LEG": "0",
        # …and the GitHub Copilot CLI leg (16zzb); its gate is test_the_copilot_leg_sees_its_own_defect.py.
        "SMOKE_COPILOT_LEG": "0",
        # …and the Factory Droid leg (16zzc); its gate is test_the_factory_leg_sees_its_own_defect.py.
        "SMOKE_FACTORY_LEG": "0",
        # …and the CodeBuddy Code leg (16zzd); its gate is test_the_codebuddy_leg_sees_its_own_defect.py.
        "SMOKE_CODEBUDDY_LEG": "0",
        # …and the Goose leg (16zzf); its gate is test_the_goose_leg_sees_its_own_defect.py.
        "SMOKE_GOOSE_LEG": "0",
        # …and the Kimi Code leg (16zzg); its gate is test_the_kimi_leg_sees_its_own_defect.py.
        "SMOKE_KIMI_LEG": "0",
        # …and the Junie leg (16zzh); its gate is test_the_junie_leg_sees_its_own_defect.py.
        "SMOKE_JUNIE_LEG": "0",
        # …and the Kilo Code leg (16zzi); its gate is test_the_plugin_legs_see_their_own_defect.py.
        "SMOKE_KILO_LEG": "0",
        # …and the OpenClaw leg (16zzj); its gate is test_the_plugin_legs_see_their_own_defect.py.
        "SMOKE_OPENCLAW_LEG": "0",
        # …and the Cline leg (16zzk); its gate is test_the_cline_leg_sees_its_own_defect.py.
        "SMOKE_CLINE_LEG": "0",
        # …and the VS Code leg (16zzn), which opens real VS Code; its gate is
        # test_the_vscode_leg_sees_its_own_defect.py.
        "SMOKE_VSCODE_LEG": "0",
        # …and the Cursor, Amp and Devin leg (16zzo); its gate is
        # test_the_signin_agents_leg_sees_its_own_defect.py.
        "SMOKE_SIGNIN_AGENTS_LEG": "0",
        # …and the overflow leg, which needs a BROWSER and the deployed ui behind
        # `http://localhost` — neither of which this stub is. Its own guard asks the
        # API for a package graph before launching anything, and THIS FIXTURE ANSWERS
        # THAT QUESTION (two nodes, for the ego-graph scenarios below), so the guard
        # cannot tell a scripted API from the product. A proxy for "is there a product
        # here" is satisfied by the fixture built to look like one; the switch is the
        # only honest discriminator.
        "SMOKE_OVERFLOW_LEG": "0",
        # …and the session-feed leg (16e), whose subject is the REAL product's paging of a
        # session's trail. It files rows through the ingest route and then waits for them to
        # come back; this stub accepts the posts and has no feed to return them in, so the
        # leg would spend its whole catch-up budget sleeping in every offline run. Its
        # catch-up deliberately cannot be satisfied by a scripted answer — that is what keeps
        # it from passing against a server that does not page at all — so the switch is the
        # only honest discriminator here, exactly as for the browser legs above.
        "SMOKE_FEED_LEG": "0",
        # …and the knowledge-search leg — the second leg of 16g, which prints no
        # heading of its own — for the same reason and with the
        # same measurement behind it: left on, it launched a real browser inside
        # this offline suite and took the run from ~38s to 96s, while its own
        # "nothing here answers an expanding query" warning leaked into the
        # degradation assertion below. Every browser leg needing a line here is a
        # registry, so `test_every_browser_leg_is_switched_off_in_this_fixture`
        # derives the population from the filesystem instead of trusting this list.
        "SMOKE_KNOWLEDGE_SEARCH_LEG": "0",
        # …and the pages leg (the third of 16g): its specs sign in and open real pages, so
        # left on it would launch a browser against whatever answers on localhost.
        "SMOKE_PAGES_LEG": "0",
        # …and the MCP attribution leg (16k), the third instance of the same shape. Its
        # guard asks whether an mcp-server answers `initialize` at
        # ${SMOKE_MCP_URL:-http://localhost:8090/mcp} — and on a developer's machine the
        # real one does, so the guard can no more tell this offline suite from a live
        # stand than 16g's package-graph question could. Left on, it runs `claude -p`
        # THREE times inside a unit suite: measured at over nine minutes against seconds
        # for the rest of this directory, and long enough that the run was killed before
        # pytest printed a summary — which reads as a hung suite rather than as a leg
        # doing exactly what it says on the tin.
        "SMOKE_MCP_ATTRIBUTION_LEG": "0",
        # …and the worktree branch leg (16u), the same shape again: it starts a container from the
        # stand's mcp-server image, drives the real convention hook against whatever gateway answers
        # on this machine, and sleeps out a detector timeout. Its own assertions are covered offline
        # by tests/unit/test_mcp_server/test_a_resumed_session_still_finds_its_own_branch.py and
        # tests/unit/test_hooks/test_the_hook_names_the_session_s_own_tree.py.
        "SMOKE_WORKTREE_LEG": "0",
        # …and the agent-state leg (16v), the same shape again: it drives the real context and
        # KB-gate hooks against whatever gateway answers on this machine, and its cells only mean
        # anything when one does. Its subject is covered offline by
        # tests/unit/test_hooks/test_a_subagent_writes_only_under_its_own_directory.py and
        # tests/unit/test_hooks/test_hook_state_is_keyed_by_agent_not_only_session.py.
        "SMOKE_AGENT_STATE_LEG": "0",
        # …and the brief-by-name leg (16zj): it asks the MCP server that answers on this machine for
        # a brief and drives the real marker and gate hooks with the answer. Each of its six markers
        # is reddened offline, against a stand-in MCP server answering through the real formatter, in
        # test_the_brief_by_name_leg_sees_a_class_that_speaks_only_for_itself.py.
        "SMOKE_BRIEF_BY_NAME_LEG": "0",
        # …and the code-source leg (13b): it compares what the Code screen is answered with the tree
        # the smoke analysed, and this fixture analyses none. Each of its markers is reddened offline,
        # against a stand-in gateway, in test_the_code_source_leg_sees_a_file_without_its_source.py.
        "SMOKE_CODE_SOURCE_LEG": "0",
        # …and the hook-state leg (16x): it drives the real reanalyze and Stop hooks against whatever
        # gateway answers on this machine and waits for the batch they ask for. Each of its markers
        # is reddened offline, on a copy of the hooks against a stub stand, in
        # test_the_hook_state_leg_sees_its_own_defect.py.
        "SMOKE_HOOK_STATE_LEG": "0",
        # …and the context-delivery leg (16za): it copies the real hooks and runs the prompt hook
        # as a member it makes on the stand. Each of its four markers is reddened offline against
        # a stand-in gateway in test_the_context_delivery_leg_sees_an_ignored_limit.py.
        "SMOKE_CONTEXT_DELIVERY_LEG": "0",
        # …and the AI Chat MCP leg (16q), the same shape a fourth time: it runs the real
        # installer twice, the bridge's writer twice and `claude -p` twice against whatever
        # mcp-server answers on this machine. Its verdict is tested offline on its own, in
        # test_the_chat_mcp_leg_judges_only_what_its_evidence_supports.py.
        "SMOKE_CHAT_MCP_LEG": "0",
        # …and the AI Chat sign-in leg (16w): it runs `claude` twice through the bridge's own
        # turn handling, once on the machine's real sign-in. Its judge and each of its four
        # markers are reddened offline, on evidence its own driver wrote, in
        # test_the_chat_signin_leg_names_each_broken_promise.py.
        "SMOKE_CHAT_SIGNIN_LEG": "0",
        "SMOKE_CHAT_MIDTURN_LEG": "0",
        # …and the AI Chat model leg (16zi): it runs a real turn per promise through the
        # bridge's own turn handling with this machine's `claude`. Left on, every scenario
        # here would spawn the vendor CLI twice. Its judgement and both markers are reddened
        # offline, on recorded evidence, in test_the_chat_model_leg_sees_its_own_defect.py.
        "SMOKE_CHAT_MODEL_LEG": "0",
        # …and the tool-contract leg (16d): the stub's BASE is 127.0.0.1, which the leg reads as
        # "this machine" and answers by asking the mcp-server on localhost:8090 — the host's own,
        # not the stub — so left on here it would judge the host. Each of its three markers is
        # reddened offline, against the real server's own listing served by a stub MCP endpoint,
        # in test_the_tool_contract_leg_reads_what_the_client_reads.py.
        "SMOKE_TOOL_CONTRACT_LEG": "0",
        # …and the tool-view leg (16ze), for the same reason: on BASE 127.0.0.1 it would open two
        # sessions on the host's own mcp-server and switch one of them. Each of its three markers
        # is reddened offline — against a stub broken one way at a time, with the real server
        # over real HTTP as the control — in test_the_tool_view_leg_sees_a_global_mode.py.
        "SMOKE_TOOL_VIEW_LEG": "0",
        "SMOKE_KNOWLEDGE_FILES_LEG": "0",
        # …and the client-cap leg (16zb): it runs the machine's real `claude -p` twice, against a
        # stand-in of its own, so it would pass or fail here on the host's client rather than on
        # anything this stub serves — and add two client start-ups to every scenario. Each of its
        # three markers is reddened offline, with a scripted client broken one way at a time, in
        # test_the_client_cap_leg_measures_the_client.py.
        "SMOKE_CLIENT_CAP_LEG": "0",
        # …and the answered-by leg (16zc, ADR-166), for the same reason: it runs the machine's
        # real `claude` through the host worker's own runner against a stand-in of its own, so
        # it would judge the host's client rather than anything this stub serves. Both markers
        # are reddened offline, with a scripted client broken one way at a time, in
        # test_the_answered_by_leg_reads_the_gateways_word.py.
        "SMOKE_ANSWERED_BY_LEG": "0",
        # …and the lifecycle backstop leg (17b): it reads the Temporal schedule listing of
        # whatever stack runs on THIS machine through `docker exec`, so left on here it would
        # judge the host rather than the stub. Its verdict is reddened offline on its own, with a
        # stand-in docker, in test_the_lifecycle_backstop_leg_sees_an_unarmed_sweep.py.
        "SMOKE_LIFECYCLE_BACKSTOP_LEG": "0",
        # …and the MR-sweep leg (16n, ADR-147), for the same reason and one worse: it TRIGGERS the
        # mr-review-sweep schedule of whatever stack runs on THIS machine through `docker exec`,
        # so left on here a unit run would start a real sweep on the host. Each of its markers is
        # reddened offline, with a stand-in docker and the gateway's own response model, in
        # test_the_mr_sweep_leg_sees_a_sweep_that_never_looked.py.
        "SMOKE_MR_SWEEP_LEG": "0",
        # …and the branch-analysis leg (17c), for the same reason: it asks the orchestrator
        # container of THIS machine whether it resolves host.docker.internal, and reads its log.
        # Reddened offline on its own — against a stub API that analyses through the real
        # scripted forge — in test_the_branch_analysis_leg_sees_the_tag_taken.py.
        "SMOKE_BRANCH_ANALYSIS_LEG": "0",
        # …and the project-purge leg (17d): it counts the graph through the neo4j container of
        # THIS machine. Reddened offline on its own — against a scripted API and neo4j — in
        # test_the_project_purge_leg_sees_what_a_purge_left.py.
        "SMOKE_PROJECT_PURGE_LEG": "0",
        # …and the fork road (ADR-181), which leg 17i walks on GitHub once its project is analysed:
        # switched off with the leg below, and decided here because the road reads its own switch.
        # Reddened offline on its own in test_the_github_app_leg_sees_what_did_not_arrive.py.
        "SMOKE_FORK_MR_LEG": "0",
        # …and the GitHub tickets leg (17g, ADR-173/174), for 17c's reason and one more: it asks
        # the containers of THIS machine, and it would recreate ticketing-service here. Reddened
        # offline on its own — against a stub API that reads the real scripted GitHub through the
        # product's own adapter, and a stub docker — in
        # test_the_github_tickets_leg_sees_what_did_not_arrive.py.
        "SMOKE_GITHUB_TICKETS_LEG": "0",
        # …and the GitHub App leg (17i, OC-4.1), for 17g's reasons: it would swap THIS machine's
        # GitHub App and recreate its forge-service. Reddened offline on its own — a stub API that
        # answers through forge-service's own code over the real scripted GitHub, and a stub
        # docker — in test_the_github_app_leg_sees_what_did_not_arrive.py.
        "SMOKE_GITHUB_APP_LEG": "0",
        # …and the agent-from-network leg (17l, OC-7.3): it builds an image of this tree and installs
        # the agent from the internet into containers of THIS machine. Reddened offline on its own —
        # a stub docker and a stub API — in test_the_agent_from_network_leg_sees_what_did_not_install.py.
        "SMOKE_AGENT_FROM_NETWORK_LEG": "0",
        # …and the reanalysis leg (16r). Off by default here for the reason its
        # neighbours are — the counts are the assertion in this file — but NOT
        # unrunnable: the stub above answers both routes the leg asks, and the
        # scenarios in TestAFileThatReachesTheGraphAndLeavesIt turn it on. A leg
        # switched off in every scenario is tested by nothing, and that is exactly
        # how its three markers came to have no mutation.
        "SMOKE_REANALYZE_LEG": "1" if reanalyze_leg else "0",
        # The budget is the leg's poll deadline. One second here because the stub
        # answers instantly: on the failing scenarios the leg would otherwise spin
        # its full 120 s default before reporting what it already knows.
        **({"SMOKE_REPO_HOST_PATH": str(reanalyze_root), "SMOKE_REANALYZE_BUDGET": "1"}
           if reanalyze_leg and reanalyze_root else {}),
        # …and the tracing leg (16t). Off by default here like its neighbour above, and on in
        # TestOneRequestIsOneTraceAcrossServices. The stub answers both ends the leg asks — the
        # search and Jaeger's query API — so the leg is pointed back at it, with a one-second
        # budget because nothing here is asynchronous.
        "SMOKE_TRACING_LEG": "1" if tracing_leg else "0",
        **({"SMOKE_JAEGER_URL": base, "SMOKE_TRACING_BUDGET": "1"} if tracing_leg else {}),
        # …and the real-reviewer leg (16y). Off by default here like the two above — left on it
        # adds five lines to every scenario, and the counts are the assertion in this file — and
        # on in TestARealReviewerFindsThePlantedViolation. The stub answers every route the leg
        # asks; the budget is one second and the poll a tenth, since nothing here is asynchronous.
        "SMOKE_REVIEWER_LEG": "1" if reviewer_leg else "0",
        **({"SMOKE_REVIEWER_BUDGET": "1", "SMOKE_REVIEWER_POLL": "0.1"} if reviewer_leg else {}),
        # …and the review-range leg (16zd, ADR-169). OFF in every scenario here, deliberately: it
        # reads the commits a review must start from off the lines fixture's git HISTORY, and
        # this stub's lines project is a listing with no history behind it — the leg would be
        # asserting on nothing. It is reddened on its own, against a stand-in answering from the
        # real fixture history, in test_the_review_range_leg_sees_a_review_of_the_wrong_change.py.
        "SMOKE_REVIEW_RANGE_LEG": "0",
        "SMOKE_REVIEW_RESTART_LEG": "0",
        # …and 16y's recheck step (ADR-170). OFF in every scenario here, deliberately: it writes the
        # stamp a refused second pass leaves THROUGH `docker exec` into the stack's Neo4j, and this
        # host has docker — left on, a scenario would write into whatever stack runs on this
        # machine. It is reddened on its own, against a stand-in product and a stand-in docker, in
        # test_the_recheck_step_sees_a_verdict_reused_unconfirmed.py.
        "SMOKE_REVIEW_RECHECK": "0",
        # …and the knowledge-review leg (16zf/16zg, KC-2.10). OFF in every scenario here,
        # deliberately: it triggers schedules THROUGH `docker exec` into the stack's temporal, and
        # this host has docker — left on, a scenario would set the real stack's sweep and dispatch
        # going. It is reddened on its own, against a stand-in product, a stand-in docker and a real
        # git fixture, in test_the_knowledge_review_leg_sees_a_verdict_that_never_reached_the_reader.py.
        "SMOKE_KNOWLEDGE_REVIEW_LEG": "0",
        # The line half's reviewer is CHOSEN by the leg (ADR-165): the server's default model
        # unless a scenario names one, and Russian unless it names a language. Both scrubbed
        # below when unnamed, so a value the developer exports cannot answer for a scenario.
        **({"SMOKE_REVIEW_MODEL": reviewer_model} if reviewer_model else {}),
        **({"SMOKE_REVIEW_LANGUAGE": reviewer_language} if reviewer_language else {}),
        # Naming a fixture path is what gets the leg PAST its own guard and into
        # the code that had the bug: it creates its project against the stub,
        # defines its cleanup helpers, then fails to enrol a VM the stub does
        # not serve — which is exactly the early exit that used to end the gate.
        **({"SMOKE_WORKSPACE_REPO_PATH": "/projects/not-real"} if workspace_leg else {}),
        # Section 16h's own subject: the project it builds from the lines fixture `run-tests.sh
        # e2e` prepares. Off by default here like its neighbours — the counts are the assertion
        # in this file — and on in TestTheLinesTheGateBuildsForItself, where the stub answers
        # its project from `lines_*`, with a one-second budget since nothing here is asynchronous.
        "SMOKE_REVIEW_LINES_LEG": "1" if review_lines else "0",
        **({"SMOKE_REVIEW_LINES_REPO_PATH": "/projects/not-real-lines",
            "SMOKE_REVIEW_LINES_BUDGET": "1", "SMOKE_REVIEW_LINES_POLL": "0.1"}
           if lines_fixture else {}),
        # …and the branch pass 16h presses there after pushing a line into the host side of that
        # fixture (ADR-168). The push knob is the live red demonstration, decided here explicitly.
        # Three seconds, not one: the deadline is read in whole seconds, and a one-second budget
        # sometimes ran out between the first "still running" answer and the follow that ends it.
        "SMOKE_NEW_LINE_PUSH": "1" if new_line_push else "0",
        **({"SMOKE_REVIEW_LINES_HOST_PATH": str(lines_host),
            "SMOKE_BRANCH_PASS_BUDGET": "3", "SMOKE_BRANCH_PASS_POLL": "0.1"}
           if lines_host else {}),
    }
    if not lines_fixture:
        # A value exported by whoever runs this (run-tests.sh e2e exports it) must not turn the
        # section onto a project no scenario here described.
        env.pop("SMOKE_REVIEW_LINES_REPO_PATH", None)
    if not lines_host:
        # Same for the host side: the developer's own fixture must never receive this run's push.
        env.pop("SMOKE_REVIEW_LINES_HOST_PATH", None)
    if reviewer_model is None:
        env.pop("SMOKE_REVIEW_MODEL", None)
    if reviewer_language is None:
        env.pop("SMOKE_REVIEW_LANGUAGE", None)
    try:
        return subprocess.run(  # noqa: S603 — fixed argv, no shell
            ["bash", str(SMOKE), base],  # noqa: S607
            capture_output=True, text=True, env=env, timeout=180, check=False,
        )
    finally:
        if reviewer_out is not None:
            reviewer_out.update(
                models=list(handler.reviewer_models), rules=list(handler.reviewer_rules),
                deleted=list(handler.reviewer_rules_deleted), diff=dict(handler.reviewer_diff),
                settings=list(handler.settings_writes),
                line_models=list(handler.line_review_models),
                lines_run_reads_before_choice=handler.lines_run_reads_before_choice,
            )
        if identity_out is not None:
            identity_out.update({fqn: dict(row) for fqn, row in handler.identity_conventions.items()})
        if review_lines_out is not None:
            review_lines_out.update(
                created=list(handler.created_projects), deleted=list(handler.deleted_projects),
                asked=list(handler.review_projects),
                pass_requests=list(handler.lines_pass_requests),
                host_refs=_git_refs(lines_host) if lines_host else [],
                line_reads=list(handler.lines_reads),
                pass_starts=sorted(run["started"] for run in handler.lines_passes.values()),
            )
        if lines_host:
            shutil.rmtree(lines_host, ignore_errors=True)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_the_smoke_script_is_where_this_test_thinks_it_is() -> None:
    """A moved script would make every test below vacuous rather than red."""
    assert SMOKE.is_file(), f"{SMOKE} — the smoke this gate guards is not there"


class TestAnAnalysisThatFinishes:
    def test_a_completed_analysis_passes(self) -> None:
        result = _run_smoke(AnalysisScript([
            _reply("RUNNING", 5, "cloning"),
            _reply("COMPLETED", 100),
        ]))
        assert result.returncode == 0, result.stdout
        assert "Analysis reached COMPLETED" in result.stdout
        assert "produced a graph (53 nodes, 31 edges)" in result.stdout
        assert "0 failed" in result.stdout


class TestTheCleanupWaitsForTheDeletion:
    """ADR-180: DELETE answers 202, and the cleanup is done only when the project answers 404.

    Before ADR-180 the route answered 204 after deleting the row even when its graph purge had
    given up, and this cleanup read the 204 as done.
    """

    def test_a_deletion_that_finishes_is_seen_gone(self) -> None:
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)]))
        assert "PASS  DELETE /projects/" in result.stdout and "— gone" in result.stdout, result.stdout
        assert "did not finish" not in result.stdout, result.stdout

    def test_a_deletion_that_stops_fails_and_names_the_step(self) -> None:
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)]), deletions_never_finish=True)
        assert result.returncode != 0, result.stdout
        assert "FAIL  deleting smoke-test did not finish" in result.stdout, result.stdout
        # The product's own sentence, not the gate's guess.
        assert "graph-service timed out" in result.stdout, result.stdout


class TestAnAnalysisThatDoesNot:
    """Each of these used to PASS. That is the whole reason this file exists."""

    def test_a_run_that_never_reaches_a_terminal_state_fails(self) -> None:
        """The 2026-08-18 signature: forever RUNNING, graph already written."""
        result = _run_smoke(AnalysisScript([_reply("RUNNING", 61, "L10")]))

        assert result.returncode == 1, result.stdout
        assert "never finished" in result.stdout
        # The operator has to be able to act on it, so the last observation is
        # part of the failure, not just the fact of it.
        assert "61" in result.stdout
        assert "L10" in result.stdout

    def test_a_failed_analysis_fails_and_carries_its_cause(self) -> None:
        result = _run_smoke(AnalysisScript([
            _reply("FAILED", 5, "cloning", error="local repository target does not exist"),
        ]))

        assert result.returncode == 1, result.stdout
        assert "ended FAILED" in result.stdout
        assert "local repository target does not exist" in result.stdout

    def test_a_cancelled_analysis_is_not_a_pass(self) -> None:
        result = _run_smoke(AnalysisScript([_reply("CANCELLED", 0)]))

        assert result.returncode == 1, result.stdout
        assert "ended CANCELLED" in result.stdout

    def test_completed_with_an_empty_graph_fails(self) -> None:
        """The product IS the graph. "Finished" over nothing is not success.

        This one has never been caught by a status check anywhere in the stack:
        the analysis worker logs layers with `nodes=0, edges=0` without failing,
        and the job row reaches COMPLETED all the same.
        """
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100)], graph=Graph(nodes=0, edges=0),
        ))

        assert result.returncode == 1, result.stdout
        assert "produced no graph" in result.stdout
        assert "nodes=0 edges=0" in result.stdout

    def test_nodes_without_edges_is_still_an_empty_analysis(self) -> None:
        """A pile of files with no dependency between them is not an analysis."""
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100)], graph=Graph(nodes=53, edges=0),
        ))

        assert result.returncode == 1, result.stdout
        assert "produced no graph" in result.stdout

    def test_a_graph_without_the_fixture_s_rust_modules_fails(self) -> None:
        """The crate's files are in the graph whether Rust's layers ran or not; its modules are not."""
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100)], graph=Graph(nodes_by_type={"File": 9}),
        ))

        assert result.returncode == 1, result.stdout
        assert "built no Rust modules or files" in result.stdout

    def test_a_status_outside_the_contract_fails(self) -> None:
        """Replaces "the status starts with a capital letter" with a vocabulary."""
        result = _run_smoke(AnalysisScript([_reply("Weird", 0)]))

        assert result.returncode == 1, result.stdout
        assert "unknown status" in result.stdout


class TestTheGraphAroundOneEntity:
    """AF-245: the ego branch is a second promise on the same RPC.

    It shipped returning nodes with empty ids and a hard-coded ``edges: []``,
    and nothing reported it — a graph with no edges looks like a graph that is
    merely sparse, and a node with no label looks like a node whose name is
    off-screen. Both halves get a red case here, so the assertion that guards
    them has been watched failing rather than merely written.
    """

    def test_a_drawable_neighbourhood_passes(self) -> None:
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)]))
        assert "names every node it returns" in result.stdout
        assert "carries relationships" in result.stdout
        assert "does not exist comes back empty" in result.stdout

    def test_unnamed_nodes_fail(self) -> None:
        """The AF-98 shape: present in the count, useless on the canvas."""
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100)], graph=Graph(ego_named=False),
        ))
        assert result.returncode != 0
        assert "is not drawable" in result.stdout

    def test_a_neighbourhood_with_no_edges_fails(self) -> None:
        """The other half: the walk found the node and no relationships,

        while the whole-project view at that level plainly has them.
        """
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100)], graph=Graph(ego_edges=0),
        ))
        assert result.returncode != 0
        assert "returned no edges" in result.stdout

    def test_a_nonexistent_entity_that_resolves_to_something_fails(self) -> None:
        """An answer to a question nobody asked.

        graph-service's resolver drops leading segments hunting for a unique
        suffix, so a plausible-looking string can be silently "fixed" into a
        hit — and a near-miss reads exactly like a hit to whoever asked.
        """
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100)], graph=Graph(absent_nodes=1),
        ))
        assert result.returncode != 0
        assert "nonexistent FQN returned" in result.stdout


class TestADegradationIsReportedNotSwallowed:
    """Whether a reported degradation is a warning or a failure turns on ONE
    question: did this deployment ask for the step that degraded?

    Both branches are pinned, because getting either wrong is expensive in a
    different direction. Failing on an absent optional scanner makes the gate
    permanently red for an environment condition, and a permanently red gate
    teaches people to skim past it. Warning on a CONFIGURED step that broke lets
    a release ship with the product's core promise quietly unkept — measured
    2026-08-21, when every scan of a repository with JavaScript or TypeScript
    failed and the run still reported COMPLETED.
    """

    def test_a_degradation_with_nothing_configured_warns(self) -> None:
        result = _run_smoke(AnalysisScript([
            _reply("COMPLETED", 100, error="Scan of x via scanner-x failed"),
        ]))

        assert result.returncode == 0, result.stdout
        assert "Analysis reached COMPLETED" in result.stdout
        assert "no external source is configured" in result.stdout
        assert "1 warned" in result.stdout

    def test_a_degradation_in_a_configured_step_fails_the_gate(self) -> None:
        """The half that was missing, and the reason this class has two tests.

        The step ran because the deployment asked for it, it failed, and the run
        still says COMPLETED — so the findings are missing and nothing else in
        the product says so. A yellow line does not change an exit code, and
        the release gate reads the exit code.
        """
        result = _run_smoke(AnalysisScript(
            [_reply("COMPLETED", 100, error="Scan of x via scanner-x failed: exit 3")],
            sources=[{"source_id": "scanner-x", "url": "http://scanner-x:9000",
                      "scan_self": True}],
        ))

        assert result.returncode != 0, result.stdout
        assert "a CONFIGURED step degraded" in result.stdout
        assert "scanner-x" in result.stdout
        assert "exit 3" in result.stdout, (
            "the cause must reach the operator, not just the fact of failure"
        )


@pytest.mark.parametrize(
    ("code_that_must_stay", "why"),
    [
        ("COMPLETED", "only the terminal success state may pass"),
        ("never finished", "a run that does not finish must say so"),
        ("unknown status", "the status vocabulary is part of the contract"),
        ("produced no graph", "a completed run over an empty graph must say so"),
        ("built no Rust modules or files", "a fixture language whose layers did not run must say so"),
    ],
)
def test_the_verdict_language_is_pinned(code_that_must_stay: str, why: str) -> None:
    """The tests above match on the script's own words, so the words are pinned.

    Without this, a rename inside the script would make every assertion above
    silently unable to match — green for the same reason the original check was
    green.
    """
    text = SMOKE.read_text(encoding="utf-8")
    assert code_that_must_stay in text, why


def test_the_workspace_leg_runs_unless_it_is_switched_off() -> None:
    """The opt-out must stay an opt-OUT.

    Every other scenario here sets ``SMOKE_WORKSPACE_LEG=0`` because this
    harness is a stub API with no agent-gateway behind it. That makes the
    default invisible — and a gate leg that quietly defaults to off is a leg
    nobody is running. So one test leaves the switch alone and looks for the
    leg trying: against this stub the enrolment cannot succeed, and saying so
    is itself the proof that it was attempted.
    """
    result = _run_smoke(
        AnalysisScript([_reply("COMPLETED", 100)]), workspace_leg=True,
    )

    assert "SKIP  workspace answer leg" not in result.stdout, result.stdout
    # It got past its guard and ran far enough to need a VM.
    assert "could not enrol the smoke VM" in result.stdout, result.stdout
    # …and the leg must not END the gate. Its first cut did: a `kill` on an
    # already-dead agent inside a cleanup helper returned non-zero, `set -e`
    # took the script with it, and the run exited 1 with every assertion green,
    # no `Results:` banner, and section 17 never reclaiming its projects.
    assert "17. Cleanup" in result.stdout, result.stdout
    assert "Results:" in result.stdout, result.stdout


def test_the_isolation_leg_runs_unless_it_is_switched_off() -> None:
    """Third sibling, and the one whose failure mode was actually observed.

    On 2026-08-21 the browser leg failed on a missing Playwright browser and
    returned 1. `e2e-smoke.sh` runs under `set -euo pipefail` and calls each leg
    plainly, so that ONE non-zero return ended the script where it stood: the
    isolation leg never ran, section 17 never reclaimed the run's two projects,
    and the output simply stopped — with every assertion above it green. A gate
    that dies mid-sentence looks exactly like a gate that finished.

    So this asserts two things about the leg that came after that one:

    * it is not silently off — the opt-out must stay an opt-OUT;
    * whatever it does, the gate REACHES ITS END afterwards.

    It runs the leg for real. With docker present that means two short-lived
    containers and eight assertions about task isolation; without, the leg takes
    its announced-skip branch. Both are correct outcomes and both are accepted
    here — what is NOT accepted is silence, or a gate that stops.

    Seen red, by mutation: changing the leg's final `return 0` to `return 1`
    cuts the output off immediately after its last assertion — no section 17,
    no `Results:` — which is the incident's exact shape.

    What this does NOT cover: whether the isolation assertions are RIGHT. That
    is proven by running the leg against a deliberately shared home, where it
    reports "task B read task A's plan out of a shared ~/.claude" — a mutation
    of the production mount builder, not of the gate, and therefore not
    expressible here.
    """
    result = _run_smoke(
        AnalysisScript([_reply("COMPLETED", 100)]), isolation_leg=True,
    )

    assert "SKIP  claude-home isolation leg" not in result.stdout, result.stdout
    # It ran: either the containers came up, or it said out loud why they did not.
    ran = (
        "a task cannot read another task's plans" in result.stdout
        or "isolation leg skipped" in result.stdout
        or "isolation is UNVERIFIED" in result.stdout
    )
    assert ran, result.stdout
    # …and the gate got past it.
    assert "17. Cleanup" in result.stdout, result.stdout
    assert "Results:" in result.stdout, result.stdout


class TestTheTwoAbsencesOfAReviewedLine:
    """Section 16h: "nobody looked" and "we could not tell" must not collapse.

    Measured on the live stack 2026-09-02, and the numbers are why the section
    asserts a DIFFERENCE rather than a value::

        a branch the graph knows    200   coverage null   reason ""
        a branch it does not        200   coverage null   reason "the graph knows no branch..."

    Both 200, both null coverage. Only the reason separates two OPPOSITE facts, so
    a check on the status code — or on `coverage` — would report them identically.
    That is the shape of the `[[ "$FIRST_CHAR" =~ [A-Z] ]]` check this whole file
    exists because of, arriving on a newer surface.

    Each test below asserts WHERE the red appears, not merely that red appeared:
    a mutation caught by a neighbouring assertion reads exactly like a kill, and
    this file has already recorded that trap once.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "review-state[known-line]: unreviewed carries NO reason" in result.stdout
        assert "review-state[ghost-line]: an unknown line MUST carry a reason" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_collapsed_unknown_line_fails_on_the_ghost_half_only(self) -> None:
        """The discriminating input: the graph knows no such branch, and we say nothing.

        This is the substitution the whole review surface is built to prevent —
        "we could not tell" rendered as "nobody has reviewed this line", which
        reads as a clean bill. A build that did it would satisfy every other
        assertion in the section.
        """
        result = _run_smoke(self._completed(review_ghost_reason=""))

        assert result.returncode == 1, result.stdout
        # WHERE, not just whether: the ghost half is the one that must object.
        assert "FAIL  review-state[ghost-line]" in result.stdout
        assert "FAIL  review-state[known-line]" not in result.stdout

    def test_a_dead_review_service_fails_on_the_known_half_only(self) -> None:
        """The other road to red, and it must be told apart from the first.

        A line nobody reviewed answers with an EMPTY reason. A non-empty one here
        means the read itself failed, and the screen would then say "cannot tell"
        about a line that is merely unreviewed. Distinct label on purpose: one
        marker for both would leave the reader unable to separate a dead service
        from a lost distinction without opening the code.
        """
        result = _run_smoke(self._completed(
            review_known_reason="review-service is unreachable",
        ))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-state[known-line]" in result.stdout
        assert "FAIL  review-state[ghost-line]" not in result.stdout

    def test_a_project_with_no_branches_declares_the_skip_and_does_not_pass(self) -> None:
        """The bundled fixture is deliberately not a git tree, so this is real.

        It must WARN and say what went unchecked. A silent pass here would make
        the section a gate that is switched off everywhere it matters most — the
        exact shape `d86b84cb` records: a leg that can quietly skip is skipped
        everywhere and nobody notices.
        """
        result = _run_smoke(self._completed(branches=[]))

        assert result.returncode == 0, result.stdout
        assert "review-state not exercised" in result.stdout
        assert "WARN" in result.stdout
        # The skip names what would have lifted it: here, the switch this fixture turned off.
        # The other reason — no lines fixture at all — is TestTheLinesTheGateBuildsForItself's.
        assert "SMOKE_REVIEW_LINES_LEG=0" in result.stdout
        # The skip must not masquerade as the assertions having run.
        assert "review-state[known-line]" not in result.stdout
        # …but the supplied-diff road has no line at all, so a branchless project
        # exercises it exactly as any other does. Asserted HERE, in the scenario
        # where everything around it is skipped, because that is the input where
        # a road accidentally nested inside the branch guard would go silent.
        assert "review-supplied[never-covered]" in result.stdout


class TestARefusalIsAValue:
    """ADR-146, the half of 16h that asks about three lines with known answers.

    A refusal used to be prose only, so the MR sweep and the Review page could not
    tell "not analysed yet — ordered" from "no pass will ever analyse this". Each
    test breaks ONE line's answer and asserts that exactly its marker goes red:
    a mutation caught by a neighbouring assertion reads exactly like a kill.
    """

    #: Written out as the literals the smoke prints, not composed: the marker gate
    #: (`test_every_smoke_marker_has_a_mutation_that_reddens_it.py`) finds a
    #: mutation by the literal `"FAIL  <marker>"` in this file, and an f-string is
    #: invisible to it — measured, it reported all four as never reddened.
    _FAILS = (
        "FAIL  review-branch[refusal-is-typed]",
        "FAIL  review-branch[base-line-refused]",
        "FAIL  review-branch[first-review-typed]",
        "FAIL  review-branch[first-review-ordered]",
    )

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def _red_only(self, result: Any, fail: str) -> None:
        assert result.returncode == 1, result.stdout
        assert fail in result.stdout
        for other in self._FAILS:
            if other != fail:
                assert other not in result.stdout, other

    def test_the_live_answers_pass_every_marker(self) -> None:
        """The control, and it must show every marker PASSING — not merely a zero
        exit, which a section that skipped itself would also produce."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        for passed in (
            "PASS  review-branch[refusal-is-typed]",
            "PASS  review-branch[base-line-refused]",
            "PASS  review-branch[first-review-typed]",
            "PASS  review-branch[first-review-ordered]",
        ):
            assert passed in result.stdout, passed

    def test_a_refusal_that_lost_its_value_fails_on_its_own_marker(self) -> None:
        self._red_only(
            _run_smoke(self._completed(ghost_not_started="")),
            "FAIL  review-branch[refusal-is-typed]",
        )

    def test_a_base_line_promised_an_analysis_fails_on_its_own_marker(self) -> None:
        """The defect this half exists for: the base line answered LINE_NOT_ANALYSED
        and ordered an overlay no pass builds."""
        self._red_only(
            _run_smoke(self._completed(base_not_started="LINE_NOT_ANALYSED")),
            "FAIL  review-branch[base-line-refused]",
        )

    def test_a_new_line_refused_without_its_value_fails_on_its_own_marker(self) -> None:
        self._red_only(
            _run_smoke(self._completed(fresh_not_started="")),
            "FAIL  review-branch[first-review-typed]",
        )

    def test_a_new_line_refused_without_an_order_fails_on_its_own_marker(self) -> None:
        """The value is the same whether the order landed or not; only the words
        say which, so the words are what this marker reads."""
        self._red_only(
            _run_smoke(self._completed(fresh_reason=(
                "this line has not been analysed yet. Council could not order its "
                "analysis (graph-service unreachable). Next step: sync the branches"
            ))),
            "FAIL  review-branch[first-review-ordered]",
        )

    def test_a_listing_without_a_base_or_a_fresh_line_declares_both_skips(self) -> None:
        """Whether a project HAS such lines is the fixture's property, so their
        absence is a declared skip — never a silent pass, never a red."""
        result = _run_smoke(self._completed(branches=[{"repo_id": "repo-1", "name": "main"}]))

        assert result.returncode == 0, result.stdout
        assert "SKIP  review-branch[base-line-refused]" in result.stdout
        assert "SKIP  review-branch[first-review-typed]" in result.stdout
        # The ghost needs no pick, so it is exercised on any listing with a line.
        assert "PASS  review-branch[refusal-is-typed]" in result.stdout


class TestTheLinesTheGateBuildsForItself:
    """Section 16h's subject, built by the gate: a project that HAS lines of work.

    The smoke analyses the bundled fixture, which is not a git tree on purpose, so the
    smoke's own project has no branches — and until 2026-09-23 every line assertion of 16h
    sat behind "this project has no branches". Counted over the 16 gate logs on the
    development machine: that skip in 16 of 16 runs, and not one of the eleven line markers
    ever ran in the gate. They had been seen red only in this file, against a stub that
    handed the smoke's project a listing — the gate's real input was never the one tested.

    So the stub here keeps the smoke's own listing EMPTY, as the gate's is, and names the
    lines fixture `run-tests.sh e2e` prepares. Each mutation breaks one thing and asserts
    that exactly its marker goes red.
    """

    #: Literals, not composed: the marker gate finds a mutation by the literal
    #: `"FAIL  <marker>"` in this file, and an f-string is invisible to it.
    _FAILS = (
        "FAIL  review-lines[analysed]",
        "FAIL  review-lines[lines-recorded]",
    )

    def _script(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], branches=[], **script)

    def test_every_line_marker_runs_on_the_gates_own_input(self) -> None:
        """The control. The smoke's own project has no lines, as on every gate run, and every
        line marker still RUNS — on the project the section built — and passes."""
        seen: dict[str, list[str]] = {}
        result = _run_smoke(self._script(), review_lines=True, review_lines_out=seen)

        assert result.returncode == 0, result.stdout
        for passed in (
            "PASS  review-lines[analysed]",
            "PASS  review-lines[lines-recorded]",
            "PASS  review-state[known-line]",
            "PASS  review-state[ghost-line]",
            "PASS  review-branch[road-open]",
            "PASS  review-branch[one-answer-not-two]",
            # The arm only a line with BOTH ends on record reaches — the one that had never
            # run anywhere, since the smoke's own lines, when it had any, had no overlay.
            "PASS  review-branch[not-dispatched-into-a-refusal]",
            "PASS  review-branch[refusal-is-typed]",
            "PASS  review-branch[base-line-refused]",
            "PASS  review-branch[first-review-typed]",
            "PASS  review-branch[first-review-ordered]",
        ):
            assert passed in result.stdout, passed
        assert "review-state not exercised" not in result.stdout
        built = [name for name in seen["created"] if name.startswith("smoke-review-lines-")]
        assert len(built) == 1, seen["created"]
        # Asked about the project it BUILT — never the smoke's own, whose listing is empty.
        assert seen["asked"], "the section asked no line anything"
        assert set(seen["asked"]) == {f"project-{built[0]}"}, seen["asked"]
        # …and removed it: debris is how a gate becomes something people stop running.
        assert f"project-{built[0]}" in seen["deleted"], seen["deleted"]
        # KR-20: it read on the active line as its developer does, and a pass started AFTER the read —
        # a pass that planned before it cannot build what the read ordered.
        [read_at] = [at for at, line in seen["line_reads"] if line == REVIEWER_LINE_BRANCH]
        assert [at for at in seen["pass_starts"] if at < read_at], "the read came before the lines were recorded"
        assert [at for at in seen["pass_starts"] if at > read_at], "no pass ran after the read"

    def test_a_read_the_road_refuses_is_red_on_lines_recorded_with_its_status(self) -> None:
        """KR-20: the active line is built only because the leg reads on it — a read that did not land
        stamps nobody, and the leg says so rather than waiting out its budget for an overlay nobody asked
        for. The control above is the same run with the read answered."""
        result = _run_smoke(self._script(lines_read_status=503), review_lines=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-lines[lines-recorded]" in result.stdout
        assert "answered HTTP 503" in result.stdout
        assert "FAIL  review-lines[analysed]" not in result.stdout

    def test_an_analysis_that_fails_is_red_on_its_own_marker_with_its_cause(self) -> None:
        """Without a completed analysis there is no base line, so nothing below it can be
        asked — and the section must say WHY, never fall back to "no branches"."""
        result = _run_smoke(
            self._script(lines_analysis=_reply("FAILED", 40, error="parser-service unreachable")),
            review_lines=True,
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-lines[analysed]" in result.stdout
        assert "parser-service unreachable" in result.stdout
        assert "FAIL  review-lines[lines-recorded]" not in result.stdout
        assert "review-state[known-line]" not in result.stdout
        assert "review-state not exercised" not in result.stdout

    def test_an_analysis_that_never_finishes_is_red_on_the_same_marker(self) -> None:
        """Not reaching a terminal state inside the budget is a FAILURE, not "still going"."""
        result = _run_smoke(
            self._script(lines_analysis=_reply("RUNNING", 30, layer="L3")), review_lines=True,
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-lines[analysed]" in result.stdout
        assert "FAIL  review-lines[lines-recorded]" not in result.stdout

    def test_lines_the_pass_did_not_build_are_red_on_their_own_marker(self) -> None:
        """The pass after the first analysis recorded the lines and built no overlay — so no
        line can start a run. A broken promise of its own, told apart from a failed analysis.
        What CAN still be asked is asked: the refusals need no overlay."""
        result = _run_smoke(self._script(lines_branches=[
            {"repo_id": "repo-lines", "name": "main", "is_base": True, "status": "active",
             "overlay": {"computed_from": ""}},
            {"repo_id": "repo-lines", "name": "smoke/active-line", "is_base": False,
             "status": "active", "overlay": {"computed_from": ""}},
            {"repo_id": "repo-lines", "name": "smoke/dormant-line", "is_base": False,
             "status": "active", "overlay": {"computed_from": ""}},
        ]), review_lines=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-lines[lines-recorded]" in result.stdout
        assert "FAIL  review-lines[analysed]" not in result.stdout
        assert "PASS  review-branch[first-review-ordered]" in result.stdout

    def test_a_run_that_dies_on_the_address_it_was_started_with_is_red(self) -> None:
        """The defect of 2026-09-11, on the arm the gate's own stand never reached before."""
        result = _run_smoke(self._script(
            lines_run_state="FAILED",
            lines_failure_reason="a checkout without resolving both ends of the comparison",
        ), review_lines=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-branch[not-dispatched-into-a-refusal]" in result.stdout
        for fail in self._FAILS:
            assert fail not in result.stdout, fail

    def test_a_run_with_no_lines_fixture_names_the_variable_that_would_lift_the_skip(self) -> None:
        """The skip's only honest condition since 2026-09-23: nowhere to write the fixture — a gate
        pointed at a remote install. It is declared, and names what would lift it."""
        seen: dict[str, list[str]] = {}
        result = _run_smoke(
            self._script(), review_lines=True, review_lines_fixture=False, review_lines_out=seen,
        )

        assert result.returncode == 0, result.stdout
        assert "review-state not exercised" in result.stdout
        assert "SMOKE_REVIEW_LINES_REPO_PATH" in result.stdout
        assert not [n for n in seen["created"] if n.startswith("smoke-review-lines-")]

    def test_the_switch_keeps_the_leg_off_where_the_fixture_exists(self) -> None:
        """What the switch is FOR: `run-tests.sh e2e` exports the fixture's path whatever else is
        set, and a run with the leg switched off must build nothing — and say which it was."""
        seen: dict[str, list[str]] = {}
        result = _run_smoke(
            self._script(), review_lines=False, review_lines_fixture=True, review_lines_out=seen,
        )

        assert result.returncode == 0, result.stdout
        assert not [n for n in seen["created"] if n.startswith("smoke-review-lines-")]
        assert "SMOKE_REVIEW_LINES_LEG=0" in result.stdout

    def test_a_smoke_whose_own_project_has_lines_builds_no_second_one(self) -> None:
        """Pointed at a git tree (SMOKE_REPO_PATH), the smoke's own project carries the section
        and nothing is built: a second analysis would buy nothing and cost a minute."""
        seen: dict[str, list[str]] = {}
        result = _run_smoke(
            AnalysisScript([_reply("COMPLETED", 100)]), review_lines=True, review_lines_out=seen,
        )

        assert result.returncode == 0, result.stdout
        assert not [n for n in seen["created"] if n.startswith("smoke-review-lines-")]
        assert "review-lines[analysed]" not in result.stdout
        assert "PASS  review-state[known-line]" in result.stdout


class TestAPassBringsALinePushedAfterTheAnalysis:
    """ADR-168 in the gate: a line that reaches the repository AFTER the analysis is known to
    review once one branch pass has run to its end — and a pass that dies is said to have died.

    Production, 2026-09-25 (read-only): the review of `PROJ-10387` would not start. Every branch
    pass of its project had died on a heartbeat timeout before its only graph write since 22.09,
    so a branch pushed after that never reached the graph: review refused it as LINE_UNKNOWN,
    while the page that pressed the button said "still running" for twenty minutes. Section 16h
    asked only about lines that existed when the analysis ran, so nothing in the gate could see
    either half.

    The stub lists the pass's refs off the gate's host fixture, as the sweep lists a local
    repository: the line the leg pushes is in the listing after a pass that ended well, and only
    then. Each mutation breaks one promise and asserts that exactly its marker goes red.
    """

    #: Literals, not composed: the marker gate finds a mutation by the literal
    #: `"FAIL  <marker>"` in this file, and an f-string is invisible to it.
    _FAILS = (
        "FAIL  branch-pass[pass-finished]",
        "FAIL  branch-pass[new-branch-becomes-reviewable]",
    )

    def _script(self, **script: Any) -> AnalysisScript:  # noqa: ANN401
        return AnalysisScript([_reply("COMPLETED", 100)], branches=[], **script)

    def test_a_pass_that_ends_makes_the_pushed_line_known_to_review(self) -> None:
        """The control, on the road the defect lived on: each pass outlives its first answer, and
        the button follows the run it was handed until that run ends."""
        seen: dict[str, Any] = {}
        result = _run_smoke(self._script(), review_lines=True, review_lines_out=seen)

        assert result.returncode == 0, result.stdout
        assert "PASS  branch-pass[pass-finished]" in result.stdout
        assert "PASS  branch-pass[new-branch-becomes-reviewable]" in result.stdout
        # The line is real: the leg wrote it into the fixture, where a pass listed it.
        assert "smoke/pushed-after-analysis" in seen["host_refs"], seen["host_refs"]
        # Four passes: two of 16h's own (KR-20) — one that records the lines, one after its read on the
        # active line — then the leg's two: one to let whatever was running end, one started AFTER the
        # push. Every request after a "still running" answer named the run it continues.
        assert [r.get("follow_run_id", "") for r in seen["pass_requests"]] == [
            "", "lines-pass-1", "", "lines-pass-2", "", "lines-pass-3", "", "lines-pass-4",
        ], seen["pass_requests"]

    def test_a_pass_that_dies_is_red_with_its_own_cause(self) -> None:
        """The pass ends between two answers, as the production passes did. A button that
        stopped following the run it was handed starts a new one instead and never learns why
        the first ended — so the cause in the output is what this scenario holds."""
        result = _run_smoke(self._script(lines_pass_outcome="failed"), review_lines=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  branch-pass[pass-finished]" in result.stdout
        assert "went silent for 10 minutes" in result.stdout
        assert "FAIL  branch-pass[new-branch-becomes-reviewable]" not in result.stdout

    def test_a_pass_that_never_ends_is_a_failure_not_still_going(self) -> None:
        result = _run_smoke(self._script(lines_pass_outcome="never-finishes"), review_lines=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  branch-pass[pass-finished]" in result.stdout
        assert "still running" in result.stdout
        assert "FAIL  branch-pass[new-branch-becomes-reviewable]" not in result.stdout

    def test_a_pass_that_ends_without_writing_the_line_is_red_on_its_own_marker(self) -> None:
        """What 22.09–25.09 looked like from the review road: the line is in the repository,
        and review still does not know it."""
        result = _run_smoke(
            self._script(lines_pass_outcome="finished-without-writing"), review_lines=True,
        )

        assert result.returncode == 1, result.stdout
        assert "PASS  branch-pass[pass-finished]" in result.stdout
        assert "FAIL  branch-pass[new-branch-becomes-reviewable]" in result.stdout
        assert "LINE_UNKNOWN" in result.stdout

    def test_a_line_known_before_any_pass_leaves_the_marker_unable_to_vouch(self) -> None:
        """The leg's own control: if review knew the line before the pass ran, the answer after
        the pass says nothing about the pass — red, never a green it cannot stand behind."""
        result = _run_smoke(self._script(lines_known_before_pass=True), review_lines=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  branch-pass[new-branch-becomes-reviewable]" in result.stdout
        assert "before any pass" in result.stdout
        assert "PASS  branch-pass[pass-finished]" in result.stdout

    def test_withholding_the_push_is_red(self) -> None:
        """The knob the live gate is seen red with: no line pushed, so the pass has nothing to
        bring and review still refuses the line as unknown."""
        seen: dict[str, Any] = {}
        result = _run_smoke(
            self._script(), review_lines=True, new_line_push=False, review_lines_out=seen,
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  branch-pass[new-branch-becomes-reviewable]" in result.stdout
        assert "SMOKE_NEW_LINE_PUSH=0" in result.stdout
        assert "PASS  branch-pass[pass-finished]" in result.stdout
        assert "smoke/pushed-after-analysis" not in seen["host_refs"]

    def test_without_the_host_fixture_the_leg_says_it_did_not_run(self) -> None:
        """A declared skip whose condition is the ENVIRONMENT: nowhere on this host to push to."""
        result = _run_smoke(self._script(), review_lines=True, review_lines_host=False)

        assert result.returncode == 0, result.stdout
        assert "SKIP  branch-pass" in result.stdout
        assert "SMOKE_REVIEW_LINES_HOST_PATH" in result.stdout
        assert "PASS  branch-pass[" not in result.stdout

    def test_on_the_smokes_own_lines_the_leg_says_it_did_not_run(self) -> None:
        """Pointed at a git tree, the section asks the smoke's own project — a repository the gate
        did not make and must not write into. Said, not silently skipped."""
        seen: dict[str, Any] = {}
        result = _run_smoke(
            AnalysisScript([_reply("COMPLETED", 100)]), review_lines=True, review_lines_out=seen,
        )

        assert result.returncode == 0, result.stdout
        assert "SKIP  branch-pass" in result.stdout
        assert seen["host_refs"] == ["main"], seen["host_refs"]


class TestAFailedPassIsNotReadAsAWorkingOne:
    """Section 14 on the smoke's own project. Until ADR-168 a pass that failed inside the button's
    wait reached the gateway as an error, and `POST .../branches/sync -> 200` could only mean it
    worked. Now a failed pass is a 200 whose body says `failed`, with its cause — so the status
    alone would pass a dead pass, and the record it journals names the right trigger too."""

    def test_a_pass_that_worked_passes(self) -> None:
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)]))

        assert result.returncode == 0, result.stdout
        assert "PASS  the pass did not fail" in result.stdout

    def test_a_pass_that_failed_is_red(self) -> None:
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)], own_pass_failed=True))

        assert result.returncode == 1, result.stdout
        assert "FAIL  the pass did not fail" in result.stdout


def test_the_stubs_pass_answer_carries_every_key_the_route_returns() -> None:
    """The stub's `branches/sync` answer against the ROUTE's own return, read off its source.

    A stub that answers fewer keys than production would let the smoke pass against a shape the
    gateway cannot send, and one with more would vouch for a field that dies at the hop.
    """
    import ast  # noqa: PLC0415 — this one test reads a module as source

    route = Path(__file__).resolve().parents[3] / (
        "services/api-gateway/src/api_gateway/routes/graph.py"
    )
    tree = ast.parse(route.read_text(encoding="utf-8"))
    handler = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "sync_project_branches"
    )
    returned = [
        node.value for node in ast.walk(handler)
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict)
    ]
    assert len(returned) == 1, "the route has one dict it returns; the reading below needs it"
    route_keys = {
        key.value for key in returned[0].keys
        if isinstance(key, ast.Constant) and isinstance(key.value, str)
    }
    assert len(route_keys) >= 20, route_keys  # noqa: PLR2004 — a reading that found nothing
    assert set(_pass_answer()) == route_keys


class TestTheRoadWithNoDenominator:
    """Section 16h, second half: a caller-composed file list is never `covered`.

    Source I4 hands the product a diff and no repository. The denominator of a
    coverage rate exists because the file list comes from OUTSIDE the enumeration
    being measured; here the caller wrote the list, so the quotient is computable
    and means nothing — it would report the share of what the caller chose to
    send, published as the share of the change.

    That false maximum is the most durable one this system can produce. Every
    other source's wrong denominator is refuted by the next run, which measures
    the tree again; for this one no denominator will ever exist.

    **The material is an EMPTY file list, and that is what makes the assertion
    reachable rather than a compromise.** A run judges by group and a run with no
    units builds no group, so no model is asked anything — the road reaches a
    terminal answer with nothing mocked away. What it must still declare is
    exactly what this section checks.

    NOT covered HERE: a run that judges real units. Section 16y does, with a real
    reviewer on the host worker — see TestARealReviewerFindsThePlantedViolation below.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "review-supplied[road-open]: the route answers" in result.stdout
        assert "review-supplied[never-covered]" in result.stdout
        assert "review-supplied[says-why]" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_dispatch_that_started_nothing_fails_on_its_own_marker(self) -> None:
        """The first hop's own failure, kept apart from the seven below it.

        An empty `run_id` is how the product says it started no run — no runner,
        a refused address, a material it would not compose. There is then nothing
        to collect, so every assertion after it would redden too; without this
        marker a reader would meet seven reds and no cause.

        The neighbour is asserted SILENT deliberately: red from an adjacent guard
        is indistinguishable from red from the one under test.
        """
        result = _run_smoke(self._completed(supplied_run_id=""))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[dispatch-hands-back-a-run]" in result.stdout
        assert "FAIL  review-supplied[road-open]" not in result.stdout

    def test_a_run_still_going_is_not_read_as_an_answer(self) -> None:
        """The collection's own failure mode, and the one a poll loop invites.

        A run that has not finished carries no result. The leg must report that
        rather than read past it — an absent report treated as an empty one is
        the "0 findings, clean" reading this whole section exists against.
        """
        result = _run_smoke(self._completed(supplied_run_state="RUNNING"))

        assert result.returncode == 1, result.stdout
        # The dispatch itself was fine, so its marker must stay green.
        assert "FAIL  review-supplied[dispatch-hands-back-a-run]" not in result.stdout
        assert "FAIL  review-supplied[never-covered]" in result.stdout

    def test_a_run_that_claims_full_coverage_fails_on_the_verdict_only(self) -> None:
        """The defect itself: the road reports `covered` over a list it did not write.

        This is what a build with the origin unplumbed returns — everything else
        about the answer is correct, which is precisely why no other assertion in
        the smoke objects to it.
        """
        result = _run_smoke(self._completed(supplied_verdict="covered"))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[never-covered]" in result.stdout
        assert "FAIL  review-supplied[says-why]" not in result.stdout
        assert "FAIL  review-supplied[road-open]" not in result.stdout

    def test_a_refusal_with_no_reason_fails_on_the_reason_only(self) -> None:
        """The other road to red, and it must be told apart from the first.

        `verdict: unmeasurable` with an empty reason is what this gateway hop
        produces when a schema drops the field — the failure that has eaten four
        fields in this repository, each time with no error and no failing test.
        A reader left with only `rate: null` reads it as "the selection was
        empty", which is the opposite fact.
        """
        result = _run_smoke(self._completed(supplied_reason=""))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[says-why]" in result.stdout
        assert "FAIL  review-supplied[never-covered]" not in result.stdout

    # --- the second pass on the same answer (R3) --------------------------
    #
    # Three ways to lose block B6's state, three assertions, and the direction of
    # harm is the same in all three: what disappears is a publisher's ability to
    # tell a CHECKED run from an unchecked one, and the safe reading of "I cannot
    # tell" is the one that costs a person's attention rather than a shipped
    # defect.

    def test_the_second_pass_state_is_live_on_this_road(self) -> None:
        """The control for the three below, and it is not the class's own control.

        `test_the_live_shape_passes` asserts the coverage half. Without this one,
        every second-pass mutation could be red because the assertions never ran
        at all — the shape this base records as a mutation killed by a
        neighbouring guard.
        """
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "review-supplied[pass-declared]" in result.stdout
        assert "review-supplied[pass-performed]" in result.stdout
        assert "review-supplied[model-count-measured]" in result.stdout

    # --- step 6: the merge-request watch switch (16m) ----------------------
    #
    # Four ways for the switch to go quiet, each its own marker. They are not
    # variations of one failure: the first two lose the sweep's POPULATION and
    # its WINDOW, the third loses only the person's view of them, and the fourth
    # is the derivation that keeps the two from disagreeing. An operator acts
    # differently on each.

    def test_the_mr_watch_switch_is_live_on_this_road(self) -> None:
        """The control for the four below, and it is not the class's own.

        Without it every mutation could be red because the assertions never ran
        — the shape this base records as a mutation killed by a neighbouring
        guard. It also proves the leg does not silently take its no-project skip.
        """
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "mr-watch[switch-answers-yes]" in result.stdout
        assert "mr-watch[switch-stamps]" in result.stdout
        assert "mr-watch[window-reaches-the-reader]" in result.stdout
        assert "mr-watch[switch-off-clears-the-window]" in result.stdout

    def test_a_switch_that_refuses_to_turn_on_fails_on_its_own_marker(self) -> None:
        """The write did not land, and the sweep's population stays empty."""
        result = _run_smoke(self._completed(), mr_watch_says_no=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  mr-watch[switch-answers-yes]" in result.stdout
        assert "FAIL  mr-watch[window-reaches-the-reader]" not in result.stdout

    def test_a_switch_that_names_no_moment_fails_on_its_own_marker(self) -> None:
        """`enabled=true, enabled_at=null` — the one a truthiness check misses.

        This is the whole reason the leg asserts `is None` rather than "did it
        say yes": the answer here is affirmative and the feature is dead, because
        the stamp IS the sweep's window.
        """
        result = _run_smoke(self._completed(), mr_watch_stamp_missing=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  mr-watch[switch-stamps]" in result.stdout
        assert "FAIL  mr-watch[switch-answers-yes]" not in result.stdout

    def test_a_window_that_never_reaches_the_reader_fails_on_its_own_marker(self) -> None:
        """The schema hop, again. The sweep still works; the person is blind."""
        result = _run_smoke(self._completed(), mr_watch_field_dropped=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  mr-watch[window-reaches-the-reader]" in result.stdout
        assert "FAIL  mr-watch[switch-stamps]" not in result.stdout

    def test_switching_off_that_leaves_the_moment_fails_on_its_own_marker(self) -> None:
        """A boolean flipped without clearing the stamp keeps the project watched.

        Worse than it sounds on a shared install: the person believes they
        stopped spending model time on their merge requests, and the sweep — which
        reads the stamp, not a boolean — carries on.
        """
        result = _run_smoke(self._completed(), mr_watch_off_keeps_stamp=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  mr-watch[switch-off-clears-the-window]" in result.stdout
        assert "FAIL  mr-watch[switch-answers-yes]" not in result.stdout

    def test_a_dropped_second_pass_object_fails_on_its_own_marker(self) -> None:
        """The schema hop that has eaten four fields on this gateway.

        Nothing else about the answer changes, so no other assertion objects —
        which is exactly why the loss has been silent every previous time.
        """
        result = _run_smoke(self._completed(supplied_pass_present=False))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[pass-declared]" in result.stdout
        assert "FAIL  review-supplied[never-covered]" not in result.stdout
        assert "FAIL  review-supplied[says-why]" not in result.stdout

    def test_a_pass_reported_as_skipped_fails_on_the_outcome_only(self) -> None:
        """The regression this asserts against, and it is not hypothetical.

        `skipped` is what EVERY run of this product answered until the judge was
        built: no judge configured, so nothing was re-checked. A deployment that
        loses the judge again — unwired, misconfigured, rolled back — returns to
        exactly this answer, and the coverage half of the section stays green.
        """
        result = _run_smoke(self._completed(supplied_pass_outcome="skipped"))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[pass-performed]" in result.stdout
        assert "FAIL  review-supplied[pass-declared]" not in result.stdout
        assert "FAIL  review-supplied[model-count-measured]" not in result.stdout

    def test_an_absent_model_count_fails_even_though_zero_would_pass(self) -> None:
        """The fold this whole trio exists to forbid.

        `0` and absent are the two answers a publisher acts on in OPPOSITE ways —
        "checked, nothing refuted" against "nobody looked" — and the correct value
        on this input is `0`. So the assertion cannot be a truthiness test, and
        this mutation is the only input that tells a correct one from a folded
        one: the outcome still reads `performed`, and only the count is gone.
        """
        result = _run_smoke(self._completed(supplied_pass_dropped_by_model=None))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[model-count-measured]" in result.stdout
        assert "FAIL  review-supplied[pass-performed]" not in result.stdout
        assert "FAIL  review-supplied[pass-declared]" not in result.stdout

    # --- what the run had RULES to judge against --------------------------
    #
    # Coverage says how much was looked at and nothing about what FOR. A run
    # against an empty rulebook prints coverage byte-identically to one that
    # checked everything and found nothing — and on this deployment every
    # convention is `audience=authoring`, so that is every run there is.

    def test_the_reach_is_live_on_this_road(self) -> None:
        """The control for the two below, and it is not the class's own."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "review-supplied[reach-recorded]" in result.stdout
        assert "review-supplied[reach-names-unreachable]" in result.stdout

    def test_a_reach_that_did_not_cross_fails_on_its_own_marker(self) -> None:
        """Absent and all-zero are OPPOSITE facts, and only one is honest here.

        Zeros are correct on an empty file list — no unit, so nobody to look for
        rules for. `null` means the run recorded no reach at all, which is what a
        stored run predating the field legitimately carries. A reader handed the
        second where the first is true concludes the project has no review rules.
        """
        result = _run_smoke(self._completed(supplied_reach_present=False))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[reach-recorded]" in result.stdout
        assert "FAIL  review-supplied[never-covered]" not in result.stdout
        assert "FAIL  review-supplied[pass-declared]" not in result.stdout

    def test_a_reach_missing_its_unreachable_count_fails_on_that_marker_only(
        self,
    ) -> None:
        """The narrower loss, and the one a present `rule_reach` hides.

        The run still reports reach, three buckets and all — only the statement
        that part of the rulebook was never reachable for these files
        disappears. Nothing else about the answer changes, which is why no other
        assertion objects and why this marker has to exist separately.
        """
        result = _run_smoke(self._completed(supplied_reach_unreachable=None))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-supplied[reach-names-unreachable]" in result.stdout
        assert "FAIL  review-supplied[reach-recorded]" not in result.stdout


class TestAFindingMarkedNotAnIssueStopsCounting:
    """Section 16y's line half (ADR-162): the planted rule reviewed on 16h's active line, whose
    STORED finding a person marks "not an issue" — and restores.

    The supplied road keeps its findings in the run's answer only, so nothing there can be
    marked; the mark lives on a line's stored review, and 16h's active line is the one a review
    can run on. Its commit plants the same literal (`run-tests.sh`). Each knob breaks one thing
    and exactly its marker goes red — the neighbours are asserted SILENT.
    """

    MARKERS = (
        "review-reviewer[line-reviewer-chosen]",
        "review-reviewer[line-rule-planted]",
        "review-reviewer[line-dispatched]",
        "review-reviewer[line-finished]",
        "review-reviewer[line-finds-the-planted-violation]",
        "review-reviewer[line-signed-by-the-project-model]",
        "review-reviewer[line-answered-by-the-project-model]",
        "review-reviewer[line-written-in-the-project-language]",
        "review-reviewer[not-an-issue-stops-blocking]",
        "review-reviewer[restore-brings-it-back]",
    )

    def _script(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], branches=[], **script)

    def _run(self, **script: Any) -> subprocess.CompletedProcess[str]:
        return _run_smoke(self._script(**script), reviewer_leg=True, review_lines=True)

    def _red_is_only(self, result: subprocess.CompletedProcess[str], red: str) -> None:
        assert result.returncode == 1, result.stdout
        assert red in result.stdout, result.stdout
        for other in self.MARKERS:
            if f"FAIL  {other}" != red:
                assert f"FAIL  {other}" not in result.stdout, (other, result.stdout)
        assert "1 failed" in result.stdout, result.stdout

    def test_a_mark_that_leaves_the_counts_and_a_restore_that_returns_them_pass(self) -> None:
        """The control: every line marker runs on the project 16h built, and passes."""
        sent: dict[str, Any] = {}
        result = _run_smoke(
            self._script(), reviewer_leg=True, review_lines=True, reviewer_out=sent,
        )

        assert result.returncode == 0, result.stdout
        for marker in self.MARKERS:
            assert f"PASS  {marker}" in result.stdout, (marker, result.stdout)
        # The reviewer it chose for the line (ADR-165): the model the SERVER names default —
        # never a literal of the leg's — and a language the default is not, so a product that
        # ignored the choice could not pass by writing English.
        assert [
            (project.startswith(f"{_LINES_PROJECT}-"), body) for project, body in sent["settings"]
        ] == [(True, {"model": _OFFER.default, "language": "ru"})], sent["settings"]
        assert sent["line_models"] == [_OFFER.default]
        # …chosen only after 16h's run on the same line was read to its end: two runs on one
        # line would race for its stored review.
        assert sent["lines_run_reads_before_choice"] >= 1, sent

    def test_a_named_model_and_language_are_the_ones_chosen(self) -> None:
        """The knobs reach the choice — and a language the gate cannot tell by its script is
        declared not evaluated rather than passed."""
        sent: dict[str, Any] = {}
        result = _run_smoke(
            self._script(), reviewer_leg=True, review_lines=True, reviewer_out=sent,
            reviewer_model="claude-opus-5-5", reviewer_language="de",
        )

        assert result.returncode == 0, result.stdout
        assert [body for _, body in sent["settings"]] == [
            {"model": "claude-opus-5-5", "language": "de"},
        ], sent["settings"]
        assert "PASS  review-reviewer[line-signed-by-the-project-model]" in result.stdout
        assert "review-reviewer[line-written-in-the-project-language] not evaluated" in (
            result.stdout
        ), result.stdout

    def test_a_choice_the_product_refuses_is_its_own_red(self) -> None:
        """A model nobody offers is refused by the setting itself (ADR-165) — the refusal is the
        red, and no review runs under a reviewer nobody chose."""
        sent: dict[str, Any] = {}
        result = _run_smoke(
            self._script(), reviewer_leg=True, review_lines=True, reviewer_out=sent,
            reviewer_model="no-such-model",
        )

        self._red_is_only(result, "FAIL  review-reviewer[line-reviewer-chosen]")
        assert "is not offered" in result.stdout, result.stdout
        assert sent["line_models"] == [], "a line review ran under a reviewer nobody chose"

    def test_a_store_that_refuses_the_choice_is_the_same_red(self) -> None:
        result = self._run(review_settings_code=503)

        self._red_is_only(result, "FAIL  review-reviewer[line-reviewer-chosen]")

    def test_a_stored_review_signed_by_another_model_is_red(self) -> None:
        """A product that reviewed with another model than the chosen one signs AND runs it —
        the worker runs exactly the id it is handed — so both the signature and the answer
        name it. Two reds, and no third."""
        result = self._run(line_signed_by="claude-opus-5")

        assert result.returncode == 1, result.stdout
        reds = {
            "FAIL  review-reviewer[line-signed-by-the-project-model]",
            "FAIL  review-reviewer[line-answered-by-the-project-model]",
        }
        for marker in self.MARKERS:
            assert (f"FAIL  {marker}" in result.stdout) == (f"FAIL  {marker}" in reds), (
                marker, result.stdout,
            )
        assert "claude-opus-5" in result.stdout, result.stdout

    def test_a_line_the_gateway_answered_with_another_model_is_red(self) -> None:
        """ADR-166: signed by the chosen model, written by another — the gateway mapped the id."""
        result = self._run(line_answered_by={"qwen3-coder-plus": 1})

        self._red_is_only(result, "FAIL  review-reviewer[line-answered-by-the-project-model]")
        assert "qwen3-coder-plus" in result.stdout, result.stdout

    def test_a_line_whose_answer_named_nobody_is_red(self) -> None:
        """Empty is not "the chosen model answered": it is who-answered never reaching the
        stored review — a worker before v9, or a hop that dropped the field."""
        result = self._run(line_answered_by={})

        self._red_is_only(result, "FAIL  review-reviewer[line-answered-by-the-project-model]")

    def test_findings_written_in_english_under_a_russian_choice_are_red(self) -> None:
        result = self._run(line_written_in_english=True)

        self._red_is_only(result, "FAIL  review-reviewer[line-written-in-the-project-language]")

    def test_without_a_lines_project_the_half_is_declared_not_run(self) -> None:
        """16h off: no project to review a line of. A SKIP that says so, not a silent pass."""
        result = _run_smoke(self._script(), reviewer_leg=True, review_lines=False)

        assert result.returncode == 0, result.stdout
        assert "SKIP  review-reviewer on a line" in result.stdout
        for marker in self.MARKERS:
            assert f"PASS  {marker}" not in result.stdout, marker

    def test_a_queue_that_keeps_grading_a_marked_finding_reddens_exactly_that_marker(self) -> None:
        """The card and its merge check read the queue: a mark it ignores still blocks."""
        result = self._run(queue_counts_marked=True)

        self._red_is_only(result, "FAIL  review-reviewer[not-an-issue-stops-blocking]")

    def test_a_review_state_without_the_mark_reddens_exactly_that_marker(self) -> None:
        """The change's page reads the review state: a mark only the queue knows is half a mark."""
        result = self._run(state_shows_mark=False)

        self._red_is_only(result, "FAIL  review-reviewer[not-an-issue-stops-blocking]")
        assert "carries no mark on the finding" in result.stdout

    def test_a_refused_mark_reddens_exactly_that_marker(self) -> None:
        result = self._run(dismiss_status=403)

        self._red_is_only(result, "FAIL  review-reviewer[not-an-issue-stops-blocking]")
        assert "the mark was refused (HTTP 403)" in result.stdout

    def test_a_restore_that_leaves_the_mark_reddens_exactly_that_marker(self) -> None:
        result = self._run(restore_keeps_mark=True)

        self._red_is_only(result, "FAIL  review-reviewer[restore-brings-it-back]")

    def test_a_refused_restore_reddens_exactly_that_marker(self) -> None:
        result = self._run(restore_status=503)

        self._red_is_only(result, "FAIL  review-reviewer[restore-brings-it-back]")
        assert "the restore was refused (HTTP 503)" in result.stdout

    def test_a_line_review_that_stored_nothing_on_the_planted_line_reddens_exactly_that_marker(
        self,
    ) -> None:
        """Nothing to mark: the mark and the restore are not evaluated, and say so."""
        result = self._run(line_planted_stored=False)

        self._red_is_only(result, "FAIL  review-reviewer[line-finds-the-planted-violation]")
        assert "not an issue was not evaluated" in result.stdout

    def test_a_rule_refused_on_the_lines_project_reddens_exactly_that_marker(self) -> None:
        """A refused setup is its own red, never read as a reviewer that found nothing."""
        result = self._run(line_rule_code=503)

        self._red_is_only(result, "FAIL  review-reviewer[line-rule-planted]")

    def test_a_line_review_that_never_started_reddens_exactly_that_marker(self) -> None:
        result = self._run(line_dispatch_refused=True)

        self._red_is_only(result, "FAIL  review-reviewer[line-dispatched]")
        assert "the review queue refused the run" in result.stdout

    def test_a_line_review_that_did_not_complete_reddens_exactly_that_marker(self) -> None:
        result = self._run(line_review_state="FAILED")

        self._red_is_only(result, "FAIL  review-reviewer[line-finished]")
        assert "the reviewer refused the group" in result.stdout


class TestARealReviewerFindsThePlantedViolation:
    """Section 16y (R3): a REAL review of a supplied diff that breaks a rule the leg planted.

    16h holds the supplied road still by sending no files, so no model is asked anything. This
    leg sends one file and lets a real reviewer judge it, which is why it may assert only what
    does not depend on the model's wording. Each assertion has a knob here, and each knob reddens
    its own marker and no other: the neighbours are asserted SILENT, because red from an adjacent
    guard looks exactly like red from the one under test.
    """

    MARKERS = (
        "review-reviewer[rule-planted]",
        "review-reviewer[dispatched]",
        "review-reviewer[finished]",
        "review-reviewer[every-unit-judged]",
        "review-reviewer[finds-the-planted-violation]",
        "review-reviewer[finding-shows-its-code]",
        "review-reviewer[second-pass-performed]",
        "review-reviewer[signed-by-the-model-in-force]",
    )
    _FQN = "p1::convention/release-gate-probe-the-planted-marker-never-ships"

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def _red_is_only(self, result: subprocess.CompletedProcess[str], red: str) -> None:
        """`red` is the whole ``"FAIL  <marker>"`` line, written out at each call: the marker gate
        reads its coverage off such LITERALS, so a marker handed over bare is proof it cannot see."""
        assert result.returncode == 1, result.stdout
        assert red in result.stdout, result.stdout
        for other in self.MARKERS:
            if f"FAIL  {other}" != red:
                assert f"FAIL  {other}" not in result.stdout, (other, result.stdout)

    def test_a_reviewer_that_finds_it_passes_every_marker(self) -> None:
        """The control, and the leg's own claims held against what it SENT."""
        sent: dict[str, Any] = {}
        result = _run_smoke(self._completed(), reviewer_leg=True, reviewer_out=sent)

        assert result.returncode == 0, result.stdout
        for marker in self.MARKERS:
            assert f"PASS  {marker}" in result.stdout, (marker, result.stdout)
        # A MUST rule, for the reviewer only, naming the literal the planted line carries…
        (rule,) = sent["rules"]
        assert (rule["severity"], rule["scope"], rule["audience"]) == ("must", "project", "review")
        assert REVIEWER_PLANTED_TOKEN in rule["description"], rule
        # …removed on the way out — exactly the one it planted…
        assert len(sent["deleted"]) == 1, sent["deleted"]
        assert sent["deleted"][0].endswith(f"/conventions/{self._FQN}"), sent["deleted"]
        # …judged under the reviewer of a project that never chose one: the default (ADR-165).
        assert sent["models"] == [_OFFER.default]
        assert [project for project, _ in sent["settings"]] == [], (
            "the supplied half chose a reviewer, so it no longer shows what a project that "
            "never chose is reviewed by"
        )

    def test_a_run_signed_by_another_model_than_the_one_in_force_is_red(self) -> None:
        """ADR-165: a project that never chose is reviewed by the default the server names. A
        run signed by anyone else is a reviewer nobody chose, reading as the chosen one."""
        result = _run_smoke(
            self._completed(reviewer_signed_by="claude-opus-5"), reviewer_leg=True,
        )

        self._red_is_only(result, "FAIL  review-reviewer[signed-by-the-model-in-force]")
        assert "claude-opus-5" in result.stdout, result.stdout

    def test_a_refused_rule_is_not_read_as_a_blind_reviewer(self) -> None:
        sent: dict[str, Any] = {}
        result = _run_smoke(self._completed(reviewer_rule_code=500), reviewer_leg=True,
                            reviewer_out=sent)

        self._red_is_only(result, "FAIL  review-reviewer[rule-planted]")
        assert sent["models"] == [], "a review was started against a rule that was never planted"

    def test_a_dispatch_that_started_nothing_names_the_products_cause(self) -> None:
        result = _run_smoke(self._completed(reviewer_run_id=""), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[dispatched]")
        assert "no runner is wired" in result.stdout, result.stdout

    def test_a_failed_run_names_its_cause_and_is_not_read_further(self) -> None:
        result = _run_smoke(
            self._completed(reviewer_run_state="FAILED",
                            reviewer_failure_reason="the review group timed out after 300 s"),
            reviewer_leg=True,
        )

        self._red_is_only(result, "FAIL  review-reviewer[finished]")
        assert "the review group timed out after 300 s" in result.stdout, result.stdout
        assert "were not evaluated" in result.stdout, result.stdout

    def test_a_run_still_going_at_the_deadline_is_red_not_pending(self) -> None:
        """Never reaching a terminal state inside the budget is a FAILURE, not "still going"."""
        result = _run_smoke(self._completed(reviewer_run_state="RUNNING"), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[finished]")
        assert "still RUNNING after 1 s" in result.stdout, result.stdout

    def test_a_unit_that_failed_is_red_with_the_runs_reasons(self) -> None:
        result = _run_smoke(self._completed(reviewer_failed_units=1), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[every-unit-judged]")
        assert "the review group timed out" in result.stdout, result.stdout
        # One cause, one red: the unit that failed is the one carrying the planted line.
        assert "planted-line assertion was not evaluated" in result.stdout, result.stdout

    def test_a_finding_on_a_neighbouring_line_does_not_count(self) -> None:
        """THE discriminating case. The run still carries a finding — the seeded-rules one, and
        the planted one quoted one line off — so a leg that counted findings would pass here."""
        result = _run_smoke(self._completed(reviewer_planted_offset=1), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[finds-the-planted-violation]")

    def test_a_run_without_the_planted_finding_is_red(self) -> None:
        result = _run_smoke(self._completed(reviewer_planted_offset=None), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[finds-the-planted-violation]")

    def test_a_planted_finding_without_a_name_is_red(self) -> None:
        result = _run_smoke(self._completed(reviewer_planted_title=""), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[finding-shows-its-code]")
        assert "no title" in result.stdout, result.stdout

    def test_a_planted_finding_without_its_code_is_red(self) -> None:
        """The code is cut by review-service from the hunk the quote matched, so a placed
        finding that crosses without it lost it on a hop — never a reviewer's choice."""
        result = _run_smoke(self._completed(reviewer_planted_excerpt=False), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[finding-shows-its-code]")
        assert "no excerpt" in result.stdout, result.stdout

    def test_no_finding_on_the_line_is_one_red_not_two(self) -> None:
        """With nothing on the planted line there is no finding to read a name and code off —
        the missing finding is the one cause, reported once."""
        result = _run_smoke(self._completed(reviewer_planted_offset=None), reviewer_leg=True)

        assert "FAIL  review-reviewer[finding-shows-its-code]" not in result.stdout, result.stdout
        assert "name and code were not evaluated" in result.stdout, result.stdout

    def test_a_skipped_second_pass_is_red(self) -> None:
        result = _run_smoke(self._completed(reviewer_pass_outcome="skipped"), reviewer_leg=True)

        self._red_is_only(result, "FAIL  review-reviewer[second-pass-performed]")

    def test_no_host_worker_is_a_declared_skip_and_not_a_second_red(self) -> None:
        """The skip is keyed on 15d's answer — a different job on the same queue — which is red
        on its own when the worker is absent. So the leg says why it did not run, plants nothing,
        and adds no red of its own to the one that already names the cause."""
        sent: dict[str, Any] = {}
        result = _run_smoke(
            self._completed(), reviewer_leg=True, reviewer_out=sent,
            suggest_branch_code=503, suggest_branch_detail="no agent-job-worker took the job",
        )

        assert "FAIL  host-jobs[a-worker-took-it]" in result.stdout, result.stdout
        assert "SKIP  review-reviewer — section 15d found no host worker" in result.stdout
        for marker in self.MARKERS:
            assert marker not in result.stdout, (marker, result.stdout)
        assert sent["rules"] == [], "a rule was planted for a review that could not run"

    def test_the_switch_turns_it_off_out_loud(self) -> None:
        sent: dict[str, Any] = {}
        result = _run_smoke(self._completed(), reviewer_out=sent)

        assert "SKIP  review-reviewer leg (SMOKE_REVIEWER_LEG=0)" in result.stdout, result.stdout
        assert sent["rules"] == []


class TestTheBranchReviewRoad:
    """Section 16h: starting a review of a LINE, and the run it hands back.

    Written 2026-09-11 for a defect no unit test could see. review-service handed
    back a run id for a line whose overlay ends were unresolved; the measurement
    workflow's prologue refuses such an address as its FIRST statement, so the run
    failed — and the MR sweep, which stamps a watermark on the strength of a run
    id, had already recorded that head as reviewed. A head recorded as reviewed is
    never retried, so the line was dropped silently and for good.

    Why the layer matters: in-process, the fake standing in for the measurement
    workflow was written by the author who held the belief, so it answered happily
    and one test asserted the defect outright. Here the prologue is really on the
    other end.

    The default script is a REFUSAL, because that is what the product answers for
    the population the leg was written for — a branch nobody has analysed. Which
    arm the leg takes is a property of the FIXTURE, never of the mechanism, and
    the leg says which one it took rather than skipping in silence.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "review-branch[road-open]" in result.stdout
        assert "review-branch[one-answer-not-two]" in result.stdout
        assert "PASS  review-branch[the-caller-names-no-reviewer]" in result.stdout
        # The refusal arm: the run assertion is DECLARED skipped, not silent.
        assert "SKIP  review-branch[not-dispatched-into-a-refusal]" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_road_that_takes_a_model_reddens_exactly_that_assertion(self) -> None:
        """ADR-165: who reviews is the PROJECT's setting. A road that took a body naming a model
        would let a caller believe it chose the reviewer while the project's one judged."""
        result = _run_smoke(self._completed(branch_takes_a_model=True))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-branch[the-caller-names-no-reviewer]" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_run_that_dies_on_its_own_address_reddens_exactly_that_assertion(
        self,
    ) -> None:
        """THE defect: the road dispatched into a refusal it could have answered.

        The discriminating input is a handle carrying a run id whose run then ends
        FAILED on the prologue's unresolved-ends sentence. A leg that only checked
        the dispatch would read this as a healthy start.
        """
        result = _run_smoke(self._completed(
            branch_run_id="rb-1",
            branch_reason="",
            branch_run_state="FAILED",
            branch_failure_reason=(
                "the review run did not complete: this review asked for a "
                "checkout without resolving both ends of the comparison, so the "
                "reviewer could have stood in a tree that lacks the reviewed "
                "commit. Nothing was reviewed"
            ),
        ))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-branch[not-dispatched-into-a-refusal]" in result.stdout
        # WHERE the red is, not merely that there is one.
        assert "1 failed" in result.stdout

    def test_a_run_that_fails_for_another_reason_is_not_this_assertions_business(
        self,
    ) -> None:
        """The control that keeps the assertion narrow.

        A run can fail for reasons that are nobody's address bug — a runner
        outage, a model refusing. An assertion reddening on any FAILED state
        would make this leg a general "did the review work" check, which needs a
        model and could not live in a smoke at all.
        """
        result = _run_smoke(self._completed(
            branch_run_id="rb-1",
            branch_reason="",
            branch_run_state="FAILED",
            branch_failure_reason="the reviewer could not be reached",
        ))

        assert result.returncode == 0, result.stdout
        assert "PASS  review-branch[not-dispatched-into-a-refusal]" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_handle_carrying_both_a_run_id_and_a_cause_is_refused(self) -> None:
        """A caller given both is sent to poll a run that does not exist."""
        result = _run_smoke(self._completed(
            branch_run_id="rb-1", branch_reason="and also a reason",
        ))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-branch[one-answer-not-two]" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_handle_carrying_neither_is_refused_too(self) -> None:
        """The anomaly branch, and the one a simplification deletes first.

        Both empty is what a garbled message decodes to, and it is the case a
        "is there a run id" boolean folds into "no run" — which reads as a normal
        refusal and hides a malformed answer forever.
        """
        result = _run_smoke(self._completed(branch_run_id="", branch_reason=""))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-branch[one-answer-not-two]" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_route_that_is_gone_reddens_the_road_assertion(self) -> None:
        """The cheapest failure, and the one the other assertions cannot name."""
        result = _run_smoke(self._completed(branch_status=404))

        assert result.returncode == 1, result.stdout
        assert "FAIL  review-branch[road-open]" in result.stdout


class TestThePublicationRoute:
    """Section 16o (R4): the publish route is mounted, gated, and names its cause.

    `review:publish` reached every live company and had nothing to spend it on
    for months; step 0's own changelog recorded that the acceptance could not be
    built because the route did not exist. It does now.

    Measured against the live gateway before any of this was written, because a
    fake taught a shape nobody checked is the defect this file exists to catch::

        no token,   /review-comments                 401
        no token,   /review-comments-not-a-route      401   <- middleware, not the router
        with token, /review-comments-not-a-route      404
        with token, /review-comments, absent MR       409  {"error": "failed_precondition",
                                                            "message": "forge HTTP 404"}

    The second row is why the leg carries a SEPARATE neighbour-path control: a
    401 is answered before routing, so it cannot prove the route exists.

    What this section does NOT cover is stated in the leg itself and repeated
    here because a reader of this file sees the counts, not the leg: the SUCCESS
    path needs a forge-backed merge request, which this fixture has by
    construction no way to provide. The 2026-09-11 defect — every successful
    publish answering 500 on a Timestamp assigned to a `str` field — lives past
    a forge call, so nothing here could have caught it. What did is the
    in-process test whose fake is the generated message.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "publish[gated]" in result.stdout
        assert "publish[route-exists]" in result.stdout
        assert "publish[nothing-published]" in result.stdout
        assert "publish[cause-named]" in result.stdout
        assert "PASS  publish[journal-names-its-cause]" in result.stdout
        assert "PASS  publish[line-comment-placed-by-the-review]" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_line_comment_the_forge_is_asked_about_first_reddens_exactly_that_assertion(
        self,
    ) -> None:
        """ADR-162: a line comment is placed by the STORED review of its change, and judged
        against it before the forge is asked anything. A server that took the place from the
        request, or asked the forge first, answers with the forge's words about the
        nonexistent merge request — measured shape of the latter on the stand 2026-09-24."""
        result = _run_smoke(self._completed(publish_line_detail={
            "error": "failed_precondition", "message": "forge HTTP 404",
        }))

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[line-comment-placed-by-the-review]" in result.stdout
        assert "1 failed" in result.stdout, result.stdout

    def test_a_gate_that_posts_a_line_comment_reddens_exactly_that_assertion(self) -> None:
        result = _run_smoke(self._completed(publish_line_status=200))

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[line-comment-placed-by-the-review]" in result.stdout
        assert "PUBLISHED a line comment" in result.stdout
        assert "1 failed" in result.stdout, result.stdout

    def test_a_journal_that_reads_as_empty_reddens_exactly_that_assertion(self) -> None:
        """The defect the journal's refusal exists to prevent: a merge request whose
        notes could not be read answered as `published: []` — "holds nothing" — so
        the page offers to publish every finding again."""
        result = _run_smoke(self._completed(journal_status=200))

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[journal-names-its-cause]" in result.stdout
        assert "read as a list" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_journal_refusal_with_no_cause_reddens_exactly_that_assertion(self) -> None:
        result = _run_smoke(
            self._completed(journal_status=500, journal_detail="Internal Server Error"),
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[journal-names-its-cause]" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_gate_that_publishes_reddens_exactly_that_assertion(self) -> None:
        """The one failure this leg must never let through.

        A release gate that posts a comment into somebody's repository is worse
        than any defect it could catch — and the coordinates it sends are
        deliberately nonexistent, so a 2xx can only mean the product published
        something it should not have.
        """
        result = _run_smoke(self._completed(publish_status=200))

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[nothing-published]" in result.stdout
        assert "the gate PUBLISHED a comment" in result.stdout
        # WHERE the red is, not merely that there is one: a mutation caught by a
        # neighbouring assertion reads exactly like a kill.
        assert "1 failed" in result.stdout

    def test_a_refusal_with_no_cause_reddens_exactly_that_assertion(self) -> None:
        """The shape shipped on 2026-09-11: a refusal whose body says nothing.

        The reader of a UI page cannot open a container log, so a cause held at
        the moment of failure belongs in the response. `Internal Server Error` is
        the exact string that route answered while a comment had already been
        posted to a merge request.
        """
        result = _run_smoke(
            self._completed(publish_status=500, publish_detail="Internal Server Error"),
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[cause-named]" in result.stdout
        assert "the refusal carries no cause" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_route_that_answers_without_a_token_reddens_exactly_that_assertion(self) -> None:
        """The gate must be MOUNTED — a publish route reachable unauthenticated is
        the whole authorisation story gone, and no other assertion here notices."""
        result = _run_smoke(self._completed(publish_unauthenticated=200))

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[gated]" in result.stdout
        assert "1 failed" in result.stdout

    def test_a_gateway_that_answers_every_path_reddens_exactly_that_assertion(self) -> None:
        """The control's own control.

        A 401 is answered by the auth middleware BEFORE the router, so it cannot
        prove a route exists — measured on the live gateway, where an
        unauthenticated call to a nonexistent path is also 401. This assertion is
        what separates "the route answered" from "every path answers".
        """
        result = _run_smoke(self._completed(publish_neighbour_status=409))

        assert result.returncode == 1, result.stdout
        assert "FAIL  publish[route-exists]" in result.stdout
        assert "1 failed" in result.stdout

    def test_the_success_path_is_declared_unexercised(self) -> None:
        """The skip is DECLARED, and its condition is a property of the FIXTURE.

        A skip whose condition watches the mechanism under test blinds the
        instrument exactly where the defect lives. This one turns on "the project
        is local", which no defect in the publish path can change.
        """
        result = _run_smoke(self._completed())

        assert "SKIP  publication SUCCESS path" in result.stdout
        assert "forge-backed merge request" in result.stdout
        # A SKIP, not a `warn`: `warn` feeds a counter that OTHER scenarios in this
        # file assert on, and this declaration is permanent. The control for that is
        # `TestADegradationIsReportedNotSwallowed`, which asserts "1 warned" on a run
        # this leg also touches — it went red the moment this leg used `warn`, and it
        # is the assertion that keeps the accounting honest, not a weaker one here.


class TestRepeatedFailedSignInsAreLimited:
    """Section 4b (OC-6.11): failed sign-ins for one e-mail end in 429, and another person still signs in."""

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        result = _run_smoke(self._completed())

        assert "PASS  POST /auth/login (gateway): failed sign-ins past the limit are refused" in result.stdout
        assert "PASS  POST /auth/login (nginx): failed sign-ins past the limit are refused" in result.stdout
        assert "FAIL  POST /auth/login" not in result.stdout, result.stdout

    def test_a_gateway_without_the_limit_reddens_exactly_this_step(self) -> None:
        result = _run_smoke(self._completed(), sign_in_failure_limit=0)

        assert result.returncode != 0, result.stdout
        assert "FAIL  POST /auth/login (gateway): failed sign-ins past the limit are refused" in result.stdout
        assert "FAIL  POST /auth/login (nginx): failed sign-ins past the limit are refused" in result.stdout
        assert "FAIL  POST /auth/login (gateway): another person from the same address signs in" not in result.stdout
        assert result.stdout.count("FAIL  ") == 2, result.stdout


class TestTheRightsBoundary:
    """Section 16i (R5): a caller outside the company sees nothing, an entitled one sees it.

    `rights` appeared 0 times in `e2e-smoke.sh` while the product's whole
    multi-tenant story rests on `enforce_project_permission`. Measured on the live
    stand 2026-09-02, before the leg was written::

        probe (role=user, no company)   /auth/me   200   /projects 0   /projects/{id} 404
        admin, the SAME project         /auth/me   200   /projects 16  /projects/{id} 200

    Every test below asserts WHERE the red appears. A mutation caught by a
    neighbouring assertion reads exactly like a kill, and this file has recorded
    that trap already.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "rights[token-alive]" in result.stdout
        assert "rights[project-hidden]" in result.stdout
        assert "rights[control-visible]" in result.stdout
        assert "rights[list-empty]" in result.stdout
        assert "rights[list-control]" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_project_visible_to_an_outsider_reddens_exactly_that_assertion(self) -> None:
        """The defect the leg exists for: the boundary stops hiding the project."""
        result = _run_smoke(self._completed(), probe_sees_project=200)

        assert result.returncode != 0, result.stdout
        assert "FAIL  rights[project-hidden]" in result.stdout
        # …and NOT its neighbours. Without this the mutation could be dying on the
        # control and still look like a kill.
        assert "FAIL  rights[control-visible]" not in result.stdout
        assert "FAIL  rights[token-alive]" not in result.stdout

    def test_an_entitled_caller_seeing_nothing_reddens_the_control(self) -> None:
        """An API that hides the project from EVERYONE is not a rights boundary.

        This is the half that stops the leg passing on a broken route, a deleted
        project or a dead graph — each of which answers the outsider exactly as a
        correct gateway does.
        """
        result = _run_smoke(self._completed(), admin_projects=[])

        assert result.returncode != 0, result.stdout
        assert "FAIL  rights[list-control]" in result.stdout
        assert "FAIL  rights[list-empty]" not in result.stdout

    def test_a_listing_that_leaks_a_project_reddens_exactly_that_assertion(self) -> None:
        """Hiding one project by id is not the same mechanism as scoping a list.

        Without this the leg could pass on a gateway that hides `/projects/{id}`
        correctly and hands every tenant's rows to `/projects` — the leak that is
        actually worth catching, because nobody has to guess an id to hit it.
        """
        result = _run_smoke(
            self._completed(), probe_projects=[{"id": "p1", "name": "not-yours"}],
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  rights[list-empty]" in result.stdout
        assert "FAIL  rights[list-control]" not in result.stdout
        assert "FAIL  rights[project-hidden]" not in result.stdout

    def test_hiding_the_project_from_everyone_reddens_the_visibility_control(self) -> None:
        """The half that stops "404 to all" from reading as a rights boundary.

        A deleted project, a broken route or a dead graph answers the outsider
        exactly as a correct gateway does. Only the entitled caller's 200 tells
        the two apart, so it has to be able to fail on its own.
        """
        result = _run_smoke(self._completed(), admin_sees_project=404)

        assert result.returncode != 0, result.stdout
        assert "FAIL  rights[control-visible]" in result.stdout
        assert "FAIL  rights[project-hidden]" not in result.stdout

    def test_a_dead_probe_token_reddens_the_positive_control(self) -> None:
        """A denial to a dead token is not a denial about rights.

        The leg would otherwise pass on a login that silently stopped working:
        every assertion about hiding would hold, for the wrong reason.
        """
        result = _run_smoke(self._completed(), probe_token_dead=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  rights[token-alive]" in result.stdout

    def test_a_login_the_leg_cannot_make_is_a_declared_skip(self) -> None:
        """Not a silent pass, and not a failure of the product either.

        A leg that cannot obtain a non-admin token has verified nothing, and must
        say so — the gate's own rule 4. The assertion is on the WARN text: a skip
        that does not name what went unverified is indistinguishable from a leg
        that was switched off.
        """
        result = _run_smoke(self._completed(), probe_login_fails=True)

        assert "WARN  the smoke's own user could not log in" in result.stdout
        assert "the rights boundary is NOT verified" in result.stdout
        assert "rights[project-hidden]" not in result.stdout
        # The skip must not fail the gate — a leg never returns non-zero.
        assert result.returncode == 0, result.stdout

    def test_the_leg_is_on_by_default_here(self) -> None:
        """Its neighbours are switched off in this fixture; this one must not be.

        A leg exercised by no scenario is a leg nothing tests, and the switch is
        the only honest way to tell that from a leg that runs and passes.
        """
        off = _run_smoke(self._completed(), rights_leg=False)

        assert "rights[project-hidden]" not in off.stdout
        assert "WARN  rights leg switched off" in off.stdout
        assert off.returncode == 0, off.stdout


class TestTheExportPromise:
    """Section 16j: a bundle that names its project and carries its content.

    `export-knowledge` and `import-knowledge` appeared **0 times** in every smoke
    leg (measured 2026-09-02; the same instrument found `review-state` 9 times and
    `/stats` 3, so it can see what is present). Both are named by the convention's
    own examples of a promise a person starts and expects to finish.

    The leg asserts a VALUE, not a form: the bundle is cross-checked against an
    INDEPENDENT read of the same project. Every test below asserts WHERE the red
    appears — a mutation caught by a neighbouring assertion reads exactly like a
    kill, and this file has recorded that trap already.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        for marker in (
            "export[bundle-arrives]",
            "export[names-its-project]",
            "export[carries-content]",
            "export[counts-agree]",
            "export[hidden-from-outsider]",
            "export[bundle-carries-the-globs]",
            "export[round-trip-globs]",
        ):
            assert marker in result.stdout, marker
        assert "0 failed" in result.stdout

    def test_a_bundle_naming_another_project_reddens_exactly_that_assertion(self) -> None:
        """A 200 carrying somebody else's knowledge is what a status check cannot see."""
        result = _run_smoke(self._completed(), export_bundle_name="some-other-project")

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[names-its-project]" in result.stdout
        assert "FAIL  export[carries-content]" not in result.stdout
        assert "FAIL  export[counts-agree]" not in result.stdout

    def test_an_empty_export_reddens_the_content_control_and_not_the_agreement(self) -> None:
        """The test that proves the content control is load-bearing.

        Both sides are emptied, so "the counts agree" is satisfied at 0 == 0 — an
        export that lost everything passes the agreement check. Only the separate
        assertion that the bundle carries something at all tells them apart, and
        every project is created with the default convention set, so zero is never
        the honest answer.
        """
        result = _run_smoke(self._completed(), export_conventions=0, listed_conventions=0)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[carries-content]" in result.stdout
        assert "FAIL  export[counts-agree]" not in result.stdout

    def test_a_bundle_disagreeing_with_the_listing_reddens_the_agreement(self) -> None:
        """The cross-check itself: two independent reads of one project must agree."""
        result = _run_smoke(self._completed(), export_conventions=12, listed_conventions=7)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[counts-agree]" in result.stdout
        assert "FAIL  export[carries-content]" not in result.stdout

    def test_a_bundle_handed_to_an_outsider_reddens_the_boundary(self) -> None:
        """A bundle is a project's whole knowledge in one file.

        Who may take it is part of the promise, and the heavier door deserves the
        same existence-hiding check the project read gets in 16i.
        """
        result = _run_smoke(self._completed(), probe_sees_export=200)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[hidden-from-outsider]" in result.stdout
        assert "FAIL  export[names-its-project]" not in result.stdout

    def test_the_round_trip_passes_on_the_live_shape(self) -> None:
        """The half that WRITES, and the one that had no assertion anywhere.

        This test exists because the leg first shipped DECLARING the round trip
        uncoverable — reasoned from the two projects holding identical content,
        without asking what the import answers. It answers a count.
        """
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "PASS  export[round-trip]" in result.stdout

    def test_an_export_the_owner_cannot_make_reddens_the_first_assertion(self) -> None:
        """The one assertion in this leg that had no mutation of its own.

        Found by DERIVING the population rather than reading the file: every
        marker the legs print, minus the markers this file reddens — 17 against
        16, and the gap was this one. The instrument under-reported first (it knew
        `assert_status` and `PASS`/`FAIL` but not `assert_json`), which its own
        control caught by naming two markers the gate reddens and the legs
        supposedly never print.

        The red is NOT exclusive here, and that is the honest shape rather than a
        weakness: an export nobody can make takes the whole leg down with it, and
        `bundle-arrives` is the FIRST marker printed — which is what makes it the
        one a reader attributes the failure to.
        """
        result = _run_smoke(self._completed(), export_code=503)

        assert result.returncode == 1, result.stdout
        assert "FAIL  export[bundle-arrives]" in result.stdout
        # The downstream assertions fail too, and they fail on ABSENCE rather than
        # on their own subject — stated so nobody reads their red as independent
        # evidence about naming, content or the round trip.
        assert "PASS  export[names-its-project]" not in result.stdout
        assert "PASS  export[round-trip]" not in result.stdout

    def test_the_knowledge_half_passes_on_the_live_shape(self) -> None:
        """The half exempted for a day on three reasons, each read and never called.

        "No REST route creates knowledge" — `POST /{id}/knowledge` does, measured
        2026-09-02: 201 with the fqn, and the bundle carried the entry. The two
        earlier reasons named `knowledge/seed`, which is a different route: it
        walks merge-request history, which is why it fails on a local project and
        costs minutes on a forge-backed one.
        """
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "PASS  export[round-trip-knowledge]" in result.stdout

    def test_an_import_that_drops_the_entries_reddens_only_the_knowledge_half(self) -> None:
        """The discriminating input, and it is NOT the convention half's input.

        Conventions arrive with the project and knowledge does not, so an import
        can take the whole default set and drop every entry — a perfect convention
        count beside a wrong knowledge one. One assertion for both would report
        this as healthy.
        """
        result = _run_smoke(self._completed(), imported_knowledge=0)

        assert result.returncode == 1, result.stdout
        assert "FAIL  export[round-trip-knowledge]" in result.stdout
        assert "FAIL  export[round-trip]" not in result.stdout

    def test_a_bundle_carrying_no_entry_warns_instead_of_passing(self) -> None:
        """The vacuous pass this whole half exists to make impossible.

        With nothing in the bundle the round trip is satisfied at 0 == 0 by an
        import that discards everything. The leg must say the assertion did NOT
        run — and must not blame the import, which is not the half that failed.
        """
        result = _run_smoke(
            self._completed(), export_knowledge=0, imported_knowledge=0,
        )

        assert result.returncode == 0, result.stdout
        assert "PASS  export[round-trip-knowledge]" not in result.stdout
        assert "FAIL  export[round-trip-knowledge]" not in result.stdout
        assert "carried no knowledge entry" in result.stdout

    def test_a_refused_write_declares_the_skip_rather_than_hiding_it(self) -> None:
        """The seeding is a precondition, and a precondition that fails silently
        turns the assertion above into a green stamp over nothing.

        The warning names what went unverified and says the convention half still
        did — because it did, and a warning that overstates its own scope teaches
        the reader to discount the next one.

        The RUN is red, and that is not this leg's doing: `POST /{id}/knowledge`
        is also the first call of the read-back leg (16k), where a refused write
        is the failure itself rather than a missing precondition. One route, two
        readings — which is exactly right, and the assertions below keep them
        apart.
        """
        result = _run_smoke(self._completed(), knowledge_create_code=500)

        assert result.returncode != 0, result.stdout
        assert "could not write a knowledge entry" in result.stdout
        assert "PASS  export[round-trip]" in result.stdout
        assert "FAIL  knowledge-read[write-accepted]" in result.stdout

    def test_an_import_that_discards_its_payload_reddens_the_round_trip(self) -> None:
        """Identical content on both sides cannot hide this — the count can.

        "The conventions are present in the target afterwards" is satisfied by an
        import that wrote nothing, because they were already there. The response's
        count is not.
        """
        result = _run_smoke(self._completed(), imported_conventions=0)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[round-trip]" in result.stdout
        assert "FAIL  export[counts-agree]" not in result.stdout
        assert "FAIL  export[carries-content]" not in result.stdout

    def test_an_import_that_never_finishes_reddens_the_round_trip_run(self) -> None:
        """The POST answers with a run (ADR-215), so the leg reads the run back — and a run that
        stays RUNNING past the leg's budget is a failure, never "still going"."""
        result = _run_smoke(self._completed(), import_finishes=False)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[round-trip-run]" in result.stdout
        # No result arrived, so the counts it would have carried read as missing, not as zero.
        assert "FAIL  export[round-trip]" in result.stdout

    def test_a_bundle_that_nulls_the_globs_reddens_the_bundle_assertion(self) -> None:
        """What every bundle did until 2026-09-23 (ADR-148): the format encoded a path rule's
        globs as an object, and the object encoder made the list ``null``.

        The rule is still in the bundle and still counted, so the counts agree and the round
        trip reports all of them — only the globs themselves tell. The imported copy then
        governs nothing either, and that red follows from this one rather than standing beside
        it as independent evidence.
        """
        result = _run_smoke(self._completed(), export_drops_globs=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[bundle-carries-the-globs]" in result.stdout
        assert "FAIL  export[counts-agree]" not in result.stdout
        assert "PASS  export[round-trip]" in result.stdout
        assert "PASS  export[round-trip-globs]" not in result.stdout

    def test_an_import_that_drops_the_globs_reddens_only_the_imported_rule(self) -> None:
        """The import half, which had no field for the globs at all: a bundle that carried them
        arrived as a path rule governing nothing, counted as imported."""
        result = _run_smoke(self._completed(), import_drops_globs=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  export[round-trip-globs]" in result.stdout
        assert "PASS  export[bundle-carries-the-globs]" in result.stdout
        assert "PASS  export[round-trip]" in result.stdout

    def test_a_path_rule_that_could_not_be_written_declares_the_skip(self) -> None:
        """Without the rule neither globs assertion has anything to compare, and a silent pass
        over nothing is the failure this leg keeps finding. The convention round trip itself
        still runs, and still passes."""
        result = _run_smoke(self._completed(), path_rule_create_code=500)

        assert "could not write a path rule" in result.stdout
        for marker in ("export[bundle-carries-the-globs]", "export[round-trip-globs]"):
            assert f"PASS  {marker}" not in result.stdout, marker
            assert f"FAIL  {marker}" not in result.stdout, marker
        assert "PASS  export[round-trip]" in result.stdout

    def test_the_leg_is_on_by_default_here(self) -> None:
        """A leg exercised by no scenario is a leg nothing tests."""
        off = _run_smoke(self._completed(), export_leg=False)

        assert "export[names-its-project]" not in off.stdout
        assert "WARN  export leg switched off" in off.stdout
        assert off.returncode == 0, off.stdout


class TestAnEntryThatWasWrittenCanBeReadBack:
    """Section 16k — the write/read pair a customer install lost on 2026-09-07.

    The failure was not subtle from outside: `POST /knowledge` answered 503 in
    17.4 ms (the gateway's breaker refusing before the call) and
    `GET /knowledge/{fqn}` answered 504 after 357 seconds. Inside, every read of
    a knowledge entry was scanning every entity in the project to render a
    DIAGNOSTIC — eleven of those scans at once, Neo4j at 89 % of its heap — and
    the scans starved the background rebind that is the only thing which ends
    them. 19 975 unit tests were green throughout, because the scanning happens
    on a live graph and every one of them runs against a fake.

    What these tests pin is the CONTRACT, not the clock. A wall-clock assertion
    on a 53-node fixture is decorative: the broken version answers fast enough,
    so the check would be green against the defect it exists to catch.
    """

    def _completed(self, **script: Any) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)], **script)

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "PASS  knowledge-read[write-accepted]" in result.stdout
        assert "PASS  knowledge-read[read-answers]" in result.stdout
        assert "PASS  knowledge-read[same-entry]" in result.stdout
        assert "PASS  knowledge-read[anchors-answered]" in result.stdout
        assert "PASS  knowledge-read[anchors-decided]" in result.stdout

    def test_a_read_that_refuses_reddens_only_the_read(self) -> None:
        """The 504 half, reduced to a status the fixture can produce.

        The write is untouched, so `write-accepted` must stay green — a leg that
        went red end to end on one broken call would tell an operator nothing
        about which half of the pair failed, which is the whole reason the
        incident took a `SHOW TRANSACTIONS` to diagnose.
        """
        result = _run_smoke(self._completed(), knowledge_read_code=503)

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[read-answers]" in result.stdout
        assert "FAIL  knowledge-read[write-accepted]" not in result.stdout

    def test_a_read_that_answers_about_another_entry_reddens_same_entry(self) -> None:
        """The assertion that gives the 200 its meaning, and it is not theoretical.

        graph-service answers a MISSING entry with `{"error": "Knowledge entry not
        found"}` and the gateway forwards that body with HTTP 200. `read-answers`
        passes on it. Only the title tells a real answer from an envelope.
        """
        result = _run_smoke(self._completed(), knowledge_read_title="somebody else's entry")

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[same-entry]" in result.stdout
        assert "FAIL  knowledge-read[read-answers]" not in result.stdout

    def test_a_dropped_anchor_reddens_only_the_count(self) -> None:
        """`get_knowledge` carries no `response_model`, and this route's neighbours
        have eaten four fields at that hop — `deleted_at`, `deleted`, `branches`
        and `has_more`, each dropped silently with no error and no failing test.

        A narrower schema declared here later would take `pattern_bindings` the
        same way. So would a producer that quietly reported fewer anchors than the
        author wrote.
        """
        result = _run_smoke(self._completed(), knowledge_read_bindings=1)

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[anchors-answered]" in result.stdout
        assert "FAIL  knowledge-read[anchors-decided]" not in result.stdout
        assert "FAIL  knowledge-read[same-entry]" not in result.stdout

    def test_an_anchor_reported_as_unevaluated_reddens_the_verdict(self) -> None:
        """The obvious WRONG version of the fix, and the reason this marker exists.

        The repair was to stop the read measuring anchors. Done carelessly it
        reports every anchor as `unknown` — which renders as "nothing has measured
        this" on a panel, over an entry whose anchors WERE measured, seconds
        earlier, by the write. `_link_and_record` records a verdict for every
        pattern on all three write paths, so a just-written entry that reads back
        unevaluated is a defect and never a state.

        Only the first binding is mutated: the count is still right, so this
        reddens the verdict marker alone.
        """
        result = _run_smoke(self._completed(), knowledge_read_unknown=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[anchors-decided]" in result.stdout
        assert "FAIL  knowledge-read[anchors-answered]" not in result.stdout

    def test_a_create_that_returns_no_fqn_is_a_declared_skip(self) -> None:
        """Everything after the write reads THAT entry, so without an fqn four
        assertions did not run — and a leg that says nothing there is
        indistinguishable from one that passed them.

        The write half still fails on its own, which is the product's answer, not
        the leg's silence.
        """
        result = _run_smoke(self._completed(), knowledge_create_code=500)

        assert "WARN  the create returned no fqn" in result.stdout
        assert "READING an entry back is NOT verified" in result.stdout
        assert "knowledge-read[same-entry]" not in result.stdout
        assert "FAIL  knowledge-read[write-accepted]" in result.stdout

    def test_the_leg_is_on_by_default_here(self) -> None:
        """A leg exercised by no scenario is a leg nothing tests."""
        off = _run_smoke(self._completed(), knowledge_read_leg=False)

        assert "knowledge-read[read-answers]" not in off.stdout
        assert "WARN  knowledge read-back leg switched off" in off.stdout
        assert off.returncode == 0, off.stdout


class TestAConventionKeepsAnIdentityOfItsOwn:
    """Section 16z — the identity production lost eight rules to (ADR-141).

    A convention's identity was derived from its name keeping `[a-z0-9]` only, so every name with
    no Latin letter or digit became `<project>::convention/`, and create was an upsert: from April to
    September eight different rules were created on that one identity in one project, each one
    replacing the last, every creator shown a 201. Each scenario below is one way the product did
    or could lose an identity, and each must redden ITS marker and leave its neighbours alone — a
    leg that went red everywhere at once would say "something broke" and nothing about what.
    """

    _MARKERS = ("both-kept", "addressable", "duplicate-refused", "original-kept")

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes_and_leaves_nothing_behind(self) -> None:
        """The control, and the cleanup held to the stub's own record rather than to the leg."""
        table: dict[str, dict[str, Any]] = {}
        result = _run_smoke(self._completed(), identity_out=table)

        assert result.returncode == 0, result.stdout
        for marker in self._MARKERS:
            assert f"PASS  convention-identity[{marker}]" in result.stdout, (marker, result.stdout)
        assert "0 failed" in result.stdout
        assert {row["name"] for row in table.values()} == {IDENTITY_NAME_A, IDENTITY_NAME_B}
        assert all(row.get("deleted") for row in table.values()), table

    def test_the_product_before_adr_139_reddens_every_marker(self) -> None:
        """The measured defect: one empty-tailed identity for every such name, written by upsert."""
        result = _run_smoke(self._completed(), convention_identity="overwrites")

        assert result.returncode == 1, result.stdout
        assert "FAIL  convention-identity[both-kept]" in result.stdout
        assert "FAIL  convention-identity[addressable]" in result.stdout
        assert "FAIL  convention-identity[duplicate-refused]" in result.stdout
        assert "FAIL  convention-identity[original-kept]" in result.stdout

    def test_two_names_on_one_identity_with_a_tail_redden_both_kept_not_addressable(self) -> None:
        """The `…/frontend` loss: identities keep a tail, and two names still share one."""
        result = _run_smoke(self._completed(), convention_identity="shares_identity")

        assert result.returncode == 1, result.stdout
        assert "FAIL  convention-identity[both-kept]" in result.stdout
        assert "PASS  convention-identity[addressable]" in result.stdout

    def test_an_empty_tail_alone_reddens_addressable_only(self) -> None:
        """What broke approve behind the customer proxy, with nothing else wrong."""
        result = _run_smoke(self._completed(), convention_identity="empty_tail")

        assert result.returncode == 1, result.stdout
        assert "FAIL  convention-identity[addressable]" in result.stdout
        for marker in ("both-kept", "duplicate-refused", "original-kept"):
            assert f"PASS  convention-identity[{marker}]" in result.stdout, (marker, result.stdout)

    def test_a_duplicate_accepted_as_an_overwrite_reddens_refusal_and_original(self) -> None:
        """Distinct identities are not enough: create itself must not write over a taken name."""
        result = _run_smoke(self._completed(), convention_identity="accepts_duplicate")

        assert result.returncode == 1, result.stdout
        assert "FAIL  convention-identity[duplicate-refused]" in result.stdout
        assert "FAIL  convention-identity[original-kept]" in result.stdout
        assert "PASS  convention-identity[both-kept]" in result.stdout
        assert "PASS  convention-identity[addressable]" in result.stdout

    def test_a_refusal_that_wrote_anyway_reddens_original_kept_only(self) -> None:
        """The status is right and the data is gone — only the read-back can tell."""
        result = _run_smoke(self._completed(), convention_identity="refuses_but_writes")

        assert result.returncode == 1, result.stdout
        assert "FAIL  convention-identity[original-kept]" in result.stdout
        assert "PASS  convention-identity[duplicate-refused]" in result.stdout

    def test_the_leg_is_on_by_default_here(self) -> None:
        """A leg exercised by no scenario is a leg nothing tests."""
        off = _run_smoke(self._completed(), convention_identity_leg=False)

        assert "convention-identity[both-kept]" not in off.stdout
        assert "WARN  convention identity leg switched off" in off.stdout
        assert off.returncode == 0, off.stdout


class TestTheQuestionCrossesTheLanguage:
    """Leg 16zh (KC-2.26): a question in Russian finds an entry written in English.

    The live leg was seen red on the stand while the knowledge collection was still served by
    bge-small (2026-10-08, mid-move): the control passed, the Russian question found nothing.
    These arms reproduce both failures on the stub, each reddening its own marker.
    """

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_a_multilingual_index_passes_both(self) -> None:
        result = _run_smoke(self._completed())

        assert "PASS  crosslingual[en-question-finds-the-entry]" in result.stdout, result.stdout
        assert "PASS  crosslingual[ru-question-finds-the-en-entry]" in result.stdout, result.stdout

    def test_a_monolingual_index_reddens_only_the_russian_question(self) -> None:
        result = _run_smoke(self._completed(), crosslingual_index="monolingual")

        assert result.returncode != 0, result.stdout
        assert "PASS  crosslingual[en-question-finds-the-entry]" in result.stdout, result.stdout
        assert "FAIL  crosslingual[ru-question-finds-the-en-entry]" in result.stdout, result.stdout

    def test_an_entry_never_indexed_reddens_the_control_and_does_not_blame_the_language(self) -> None:
        """A miss in Russian there would say "not indexed", not "cannot cross" — declared instead."""
        result = _run_smoke(self._completed(), crosslingual_index="never-indexed")

        assert result.returncode != 0, result.stdout
        assert "FAIL  crosslingual[en-question-finds-the-entry]" in result.stdout, result.stdout
        assert "crosslingual[ru-question-finds-the-en-entry]" not in result.stdout, result.stdout
        assert "the Russian question is NOT asserted" in result.stdout, result.stdout


class TestTheImpedimentHorizonMustAgreeWithItsCount:
    """Smoke 15b: the panel's own invariant, driven from the wire.

    The section's two presence checks were seen red with a wrong PATH — but a path
    knob only proves that a missing route is caught. The invariants are about VALUES,
    and on this stand today they are true identically: with `runs_examined: 0` and no
    horizon, `(0 > 0) == (0 > 0)` holds and an empty list holds, so a run against the
    live gateway cannot tell a working panel from one that measured nothing. That
    observation is `ai-council-f1`'s, and it is why these four cases exist: they feed
    the BODY the two contradictions the invariant exists to reject, so the assertion
    is seen red for the reason it was written rather than for a 404.
    """

    def test_a_measured_population_with_no_horizon_fails(self) -> None:
        """Runs were examined and the window they cover is absent — the count then
        reads as a claim about all of history, which is the defect the field closed."""
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)], impediments={
            "impediments": [], "runs_examined": 5, "examined_since_seconds": 0,
        }))

        assert result.returncode == 1, result.stdout
        assert "a horizon exists exactly when a measured population does" in result.stdout

    def test_a_horizon_over_no_population_fails(self) -> None:
        """The mirror: a window named over rows nothing looked at."""
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)], impediments={
            "impediments": [], "runs_examined": 0,
            "examined_since_seconds": 1_757_000_000,
        }))

        assert result.returncode == 1, result.stdout
        assert "a horizon exists exactly when a measured population does" in result.stdout

    def test_impediments_listed_over_a_zero_denominator_fails(self) -> None:
        """Rows returned from a population the reader was told was never examined.

        The row is a runner OBSERVATION — it carries `refused_tools` — so
        `runs_examined` really is its denominator, and zero contradicts it.
        """
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)], impediments={
            "impediments": [{"job": "ticket_distill", "source_id": "s", "subject": "t",
                             "refused_tools": ["Bash"], "started_at_seconds": 1_757_000_000}],
            "runs_examined": 0, "examined_since_seconds": 0,
        }))

        assert result.returncode == 1, result.stdout
        assert "an unmeasured population lists no OBSERVED impediment" in result.stdout

    def test_a_self_report_over_a_zero_denominator_passes(self) -> None:
        """The control that makes the case above a measurement rather than a count.

        A self-report (section 15c) is a sentence an agent typed about itself. No run
        had to be examined for it to exist, so `runs_examined` is not its denominator
        and zero says nothing about it. Measured live 2026-09-10: one such row left on
        the stand by a peer session turned the whole release gate red, accusing the
        panel of printing over runs nobody looked at — the one thing it was not doing.

        Without this case the invariant could be narrowed to `False` and the sibling
        above would still be red for the wrong reason.
        """
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)], impediments={
            "impediments": [{"reported_by": "a peer session", "subject": "the gate",
                             "could_not": "write the entry", "refused_tools": []}],
            "runs_examined": 0, "examined_since_seconds": 0,
        }))

        assert "PASS  an unmeasured population lists no OBSERVED impediment" in (
            result.stdout
        ), result.stdout

    def test_a_dropped_field_fails(self) -> None:
        """The hop that has eaten five fields in this repository, at this route."""
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)], impediments={
            "impediments": [], "runs_examined": 12,
        }))

        assert result.returncode == 1, result.stdout
        assert "the horizon crosses the gateway" in result.stdout


class TestAnAgentsOwnWordsReachTheOperator:
    """Section 15c — the ACTIVE half of the impediments page.

    Its sibling (`TestTheImpedimentHorizonMustAgreeWithItsCount`) covers the
    PASSIVE half and cannot see this one: over a listing nobody wrote to, every
    invariant it checks is satisfied identically. The two failures below are the
    two ways this half can be broken while the page still looks alive — a row
    appears, the count is right, and either the words or the tidy-up is gone.

    Both are fed as contradictory BODIES rather than a path knob, for the reason
    the smoke's own comment gives: the path knob reddens the status and the
    presence checks, and cannot reach a value.
    """

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it, a red below could be a broken fake."""
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)]))
        assert "PASS  the agent's own words reach the operator's page" in result.stdout
        assert "PASS  an operator can take a handled report off the page" in result.stdout
        assert "PASS  the smoke leaves no report behind" in result.stdout

    def test_a_report_stripped_of_its_author_fails(self) -> None:
        """The gateway hop eating the reported half — six times and counting.

        The row still arrives, `runs_examined` is still right, and the panel keeps
        rendering the runner's observations, so nothing else in this file moves.
        """
        result = _run_smoke(
            AnalysisScript([_reply("COMPLETED", 100)]),
            reports_lose_their_author=True,
        )
        assert result.returncode != 0
        assert "FAIL  the report still says who said it" in result.stdout
        assert (
            "FAIL  a report is distinguishable from a runner observation"
            in result.stdout
        )

    def test_a_dismissal_that_does_nothing_fails(self) -> None:
        """A page that cannot be cleared fills with handled work and stops being read.

        The verdict is the doer's: a dismissal reporting `false` over a row that is
        still there is indistinguishable, from the caller, from an already-tidy
        page — which is exactly why the smoke asserts the verdict AND then asserts
        the row is gone.
        """
        result = _run_smoke(
            AnalysisScript([_reply("COMPLETED", 100)]),
            dismissal_is_a_noop=True,
        )
        assert result.returncode != 0
        assert "FAIL  an operator can take a handled report off the page" in result.stdout
        assert "FAIL  the smoke leaves no report behind" in result.stdout


#: What the gateway hands on when nobody took the suggestion: the servicer's prefix, then the
#: orchestrator's own sentence for the host queue — built from the producer, not restated, so a
#: change of wording there cannot leave this fake describing a road that no longer exists.
_UNREACHED_DETAIL = "branch-name generation failed: " + unreached_reason(
    AGENT_JOB_QUEUE, "run_suggest_branch_name", OUT_OF_BAND_PICKUP_BUDGET,
)


class TestTheHostWorkerTakesItsJobs:
    """Section 15d — a job sent to the host agent-job-worker comes back answered.

    Every other section reaches a service compose runs. This one reaches the worker compose does
    not run, whose absence dropped 325 ticket distillations between 2026-09-11 and 2026-09-15
    while this gate stayed green, because nothing in it sent that worker a job.
    """

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it, a red below could be a broken fake."""
        result = _run_smoke(AnalysisScript([_reply("COMPLETED", 100)]))
        assert "PASS  host-jobs[a-worker-took-it]" in result.stdout, result.stdout
        assert "PASS  host-jobs[the-answer-is-a-name]" in result.stdout, result.stdout

    def test_an_absent_worker_fails_and_the_server_names_it(self) -> None:
        """The measured outage. The sentence is the server's, and the gate prints it whole."""
        result = _run_smoke(
            AnalysisScript([_reply("COMPLETED", 100)]),
            suggest_branch_code=503,
            suggest_branch_detail=_UNREACHED_DETAIL,
        )
        assert result.returncode != 0
        assert "FAIL  host-jobs[a-worker-took-it]" in result.stdout
        assert "the host agent-job-worker is not running" in result.stdout
        # No name came back, so the name's own marker must not speak at all: red there would
        # send the reader to the model instead of to the missing worker.
        assert "host-jobs[the-answer-is-a-name]" not in result.stdout

    def test_a_worker_that_hands_back_nothing_fails(self) -> None:
        result = _run_smoke(
            AnalysisScript([_reply("COMPLETED", 100)]),
            suggest_branch_name="   ",
        )
        assert result.returncode != 0
        assert "FAIL  host-jobs[the-answer-is-a-name]" in result.stdout
        # The job WAS taken — blaming the worker here is the mirror-image misdirection.
        assert "PASS  host-jobs[a-worker-took-it]" in result.stdout

    def test_the_gate_outwaits_the_gateway(self) -> None:
        """The relation, not the number.

        curl's limit sits above the gateway's own transport deadline for this call, so an absent
        worker reaches the log as the server's sentence rather than as curl giving up.
        """
        found = re.search(
            r'^HOST_JOB_MAX_TIME="\$\{SMOKE_HOST_JOB_MAX_TIME:-(\d+)\}"$',
            SMOKE.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        assert found, "section 15d no longer declares its curl limit where this test reads it"
        gateway_deadline = deadline_for_budget(SUGGEST_BRANCH_NAME_BUDGET_SECONDS)
        assert gateway_deadline is not None
        assert int(found.group(1)) > gateway_deadline, (found.group(1), gateway_deadline)


class TestTheHostProcessesLeg:
    """Section 15e (RN-1.0): Prometheus scrapes both host processes, and a model answers a check.

    Each knob is one way that road breaks, and each reddens its own marker only — the other
    marker's green is asserted beside it, so attribution is measured rather than assumed.
    """

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes_both(self) -> None:
        result = _run_smoke(self._completed())
        assert "PASS  forge-destinations[complete]" in result.stdout
        assert "PASS  host-processes[scraped]" in result.stdout
        assert "PASS  connection-check[answered]" in result.stdout
        assert "claude-sonnet-5" in result.stdout

    def test_incomplete_forge_inventory_fails_the_smoke(self) -> None:
        result = _run_smoke(self._completed(), forge_inventory_complete=False)
        assert result.returncode != 0
        assert "FAIL  forge-destinations[complete]" in result.stdout
        assert "PASS  host-processes[scraped]" in result.stdout

    def test_a_process_that_does_not_answer_its_scrape_is_named(self) -> None:
        result = _run_smoke(self._completed(), host_process_down="claude-bridge")
        assert result.returncode != 0
        assert "FAIL  host-processes[scraped]: not answering their scrape: claude-bridge" in result.stdout
        assert "PASS  connection-check[answered]" in result.stdout

    def test_an_unreachable_prometheus_is_not_a_healthy_host(self) -> None:
        result = _run_smoke(self._completed(), host_processes_reachable=False)
        assert result.returncode != 0
        assert "FAIL  host-processes[scraped]: Prometheus did not answer: ConnectError" in result.stdout

    def test_a_check_that_could_not_run_prints_the_server_s_sentence(self) -> None:
        result = _run_smoke(
            self._completed(), connection_check_code=503,
            connection_check_detail="the connection check could not run: the host agent-job-worker is not running",
        )
        assert result.returncode != 0
        assert "FAIL  connection-check[answered]: HTTP 503: the connection check could not run" in result.stdout
        assert "PASS  host-processes[scraped]" in result.stdout

    def test_a_model_that_did_not_answer_prints_its_words(self) -> None:
        result = _run_smoke(
            self._completed(), connection_check_verdict="not_answered",
            connection_check_reason="API Error: 401 invalid token",
        )
        assert result.returncode != 0
        assert "FAIL  connection-check[answered]: not_answered: API Error: 401 invalid token" in result.stdout

    def test_the_gate_outwaits_the_gateway(self) -> None:
        """The relation, not the number: curl waits past the gateway's own deadline for the check."""
        found = re.search(
            r'^HOST_CHECK_MAX_TIME="\$\{SMOKE_HOST_CHECK_MAX_TIME:-(\d+)\}"$',
            SMOKE.read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        assert found, "section 15e no longer declares its curl limit where this test reads it"
        gateway_deadline = deadline_for_budget(CONNECTION_CHECK_BUDGET_SECONDS)
        assert gateway_deadline is not None
        assert int(found.group(1)) > gateway_deadline, (found.group(1), gateway_deadline)



def _mutated_installer(old: str, new: str) -> str:
    """The real installer with ONE line changed — and the change must land.

    A `.replace` on text that has moved is a no-op that returns the healthy
    script, and a healthy script makes the mutation test pass for the wrong
    reason. The count is asserted so the test dies at the mutation instead.
    """
    text = INSTALLER.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"the installer no longer carries this line once: {old!r}"
    return text.replace(old, new)


#: Since HK-4.1 step 1c the installer is a loader: it gets this machine's build ready and runs the
#: program's whole install (`council-hooks install`). A mutation of what the program does is put
#: where the loader runs it — before, to change the machine the install starts on; after, to leave
#: the machine as a broken program would; or on the line itself — so every step it does not touch is
#: the real one. These are the loader's lines it anchors on.
_THE_INSTALL = 'AI_COUNCIL_HOOKS_ROOT="$HOOKS_DIR" "$STAGED_BUILD" install "$@" --program "$STAGED_PLATFORM"\n'
_AFTER_THE_INSTALL = '\n_rc=$?\n'
_UNINSTALL_STEP = '  AI_COUNCIL_HOOKS_ROOT="$HOOKS_DIR" "$_program" install --uninstall "$@"\n'


def _installer_that_first(body: str) -> str:
    """The real installer with `body` run just before the program's install."""
    return _mutated_installer("set +e\n" + _THE_INSTALL, body + "set +e\n" + _THE_INSTALL)


def _installer_that_then(body: str) -> str:
    """The real installer with `body` run right after the program's install."""
    return _mutated_installer(_AFTER_THE_INSTALL, _AFTER_THE_INSTALL + body)


#: On an update (a report of the last install is there), Claude Code's skill is left as it was before
#: the install ran: put back if the program put it back, taken away if the program made it.
_THE_SKILL_KEPT_AS_IT_WAS = (
    's="${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills/ai-council"; m="$HOOKS_DIR/../.skill-mutation"; rm -rf "$m"\n'
    'if [ -f "$HOOKS_DIR/.ai-council-install-report.json" ]; then\n'
    '  mkdir -p "$m"; if [ -e "$s" ] || [ -L "$s" ]; then cp -P -R "$s" "$m/skill"; else : > "$m/absent"; fi\n'
    'fi\n',
    'if [ -f "$m/absent" ]; then rm -rf "$s"; elif [ -e "$m/skill" ] || [ -L "$m/skill" ]; then\n'
    '  rm -rf "$s"; mv "$m/skill" "$s"; fi; rm -rf "$m"\n',
)


def _build_around(before: str, after: str) -> str:
    """This machine's build as a broken program would be: the real program's `install` with `before`
    run just before it and `after` right after it, every other command the real program's. Both the
    loader's install and the self-update run it — the update runs the archive's build (HK-D16)."""
    real = council_hooks_program()
    return (
        "#!/bin/sh\n"
        'HOOKS_DIR="${AI_COUNCIL_HOOKS_ROOT:-$HOME/.claude/hooks}"; PROGRAM_DIR="$HOOKS_DIR/ai-council-bin"\n'
        f'[ "$1" = install ] || exec "{real}" "$@"\n'
        f'{before}"{real}" "$@"\n_rc=$?\n{after}exit "$_rc"\n'
    )


def _python_over(path: str, edit: str) -> str:
    """Shell lines running `edit` (Python over `d`, the parsed JSON at `path`) and writing `d` back."""
    return "".join(f"{line}\n" for line in [
        f'AC_MUTATED="{path}" PROGRAM="$PROGRAM_DIR/council-hooks" python3 - <<\'MUTATION\'',
        "import json, os, subprocess",
        'p = os.environ["AC_MUTATED"]',
        "d = json.load(open(p))",
        *edit.splitlines(),
        'json.dump(d, open(p, "w"), indent=2)',
        "MUTATION",
    ])


def _installer_that_then_edits_settings(edit: str) -> str:
    """The real installer after which `edit` (Python over `d`, the parsed `settings.json`) leaves the
    file as a broken program would write it, while every other step is the real one."""
    return _installer_that_then(_python_over("${CLAUDE_CONFIG_DIR:-$HOME/.claude}/settings.json", edit))


def _installer_that_then_reports(edit: str) -> str:
    """The real installer after which `edit` (Python over `d`, the install's report for Council) changes
    what the computer reports, and the report is sent again — Council's record as a program that
    composed it so would leave it."""
    return _installer_that_then(
        _python_over("$HOOKS_DIR/.ai-council-install-report.json", edit)
        + '"$PROGRAM_DIR/council-hooks" report-machine || true\n'
    )


class TestTheInstallOneLiner:
    """Section 16p — the install one-liner fetched from a served Council.

    The installer's own tests (tests/unit/test_hooks/test_install_hooks.py) build
    the archive from the checkout and serve it from the test process, so they
    prove the SCRIPT and say nothing about the channel a remote developer
    actually uses. This leg fetches from the origin, installs twice into a
    throwaway HOME, and asserts what a customer would lose: a config key they
    changed, a hook they edited, and the notice that says what was replaced.

    Each knob below reddens its own marker, and the tests say what ELSE reddens
    where the red is not exclusive — attribution is measured, not assumed.
    """

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes(self) -> None:
        """The control: a faithful channel, six greens, no skip."""
        channel = HooksChannel()
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=channel)

        assert result.returncode == 0, result.stdout
        for marker in (
            "channel-served", "windows-loader-served", "digest-advertised", "manifest-recorded",
            "program-runs", "agents-named",
            "user-config-survives", "user-edit-kept-and-named", "notice-reaches-the-prompt",
            "program-trouble-is-said", "machine-reported", "refused-level-reported", "unchecked-level-reported",
            "update-reaches-every-agent", "update-installs-a-new-agent", "update-clears-a-gone-agent",
            "update-clears-a-retired-agent", "uninstall-takes-only-its-own", "renders-through-the-origin",
            "bridge-keeps-the-install-current",
        ):
            assert f"PASS  hooks-install[{marker}]" in result.stdout, result.stdout
        assert "PASS  wiring[installed]" in result.stdout, result.stdout
        assert "PASS  wiring[restored]" in result.stdout, result.stdout
        assert len(channel.revoked) == 3 and channel.keys == {}, "the keys the leg minted must not outlive it"
        assert channel.machines == {}, "the computers the leg's installs reported must not outlive it"
        assert channel.keys == {}
        assert "NOT verified" not in result.stdout.split("16p.")[1].split("---")[0]

    def test_the_leg_is_off_unless_switched_on(self) -> None:
        """Off is a DECLARED skip, so a gate run without it cannot read as coverage."""
        result = _run_smoke(self._completed(), hooks_leg=False)

        assert "SKIP  hooks install leg (SMOKE_HOOKS_INSTALL_LEG=0)" in result.stdout, result.stdout
        assert "hooks-install[" not in result.stdout
        # A SKIP, not a WARN: the degradation scenarios assert an exact warning
        # count, and a switched-off leg must not move it.
        assert "0 warned" in result.stdout, result.stdout

    def test_an_archive_that_does_not_arrive_reddens_the_channel_and_stops(self) -> None:
        """Nothing below the channel can run without the archive — so the leg says
        so and returns, and the gate still reaches its own cleanup."""
        result = _run_smoke(
            self._completed(), hooks_leg=True, hooks=HooksChannel(archive_code=404),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[channel-served]" in result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout
        assert "NOT verified" in result.stdout
        assert "Results:" in result.stdout

    def test_a_windows_loader_other_than_this_tree_s_reddens_only_its_marker(self) -> None:
        """The origin serves a stale `install-hooks.ps1`: a Windows machine would install from it. The
        Linux road does not read it, so nothing else reddens."""
        channel = HooksChannel(windows_loader=b"# an older loader\r\n")
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=channel)

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[windows-loader-served]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    def test_a_lying_digest_reddens_the_digest_and_the_update_that_trusts_it(self) -> None:
        """The trigger the self-update acts on. A stale digest beside a fresh
        archive is the drift `test_hooks_tarball_covers_registrations` guards at
        build time; this is the same promise read off the wire. NOT exclusive, and stated: the
        update the leg starts installs what it fetched, records a version other than the one
        advertised and ends `digest-mismatch`, so the four update markers redden as its
        consequence, each naming the verdict."""
        result = _run_smoke(
            self._completed(), hooks_leg=True, hooks=HooksChannel(digest_lies=True),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[digest-advertised]" in result.stdout
        update = [line for line in result.stdout.splitlines() if "FAIL  hooks-install[update-" in line]
        assert len(update) == 4 and all("digest-mismatch" in line for line in update), update
        # The bridge's check (HK-D21) trusts the same digest, so it cannot report the install current.
        assert "FAIL  hooks-install[bridge-keeps-the-install-current]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 6, result.stdout

    def test_an_installer_that_records_no_manifest_reddens_the_manifest(self) -> None:
        """An empty manifest is the pre-2026-09-14 shape: the next update then
        cannot tell an edit from an upstream change. The second install still
        preserves (everything reads as edited), so the other markers stay green.
        The manifest is the program's (`council-hooks install tree`), so the served
        installer empties it right after the program wrote it."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_installer_that_then(
                'python3 -c \'import json, sys; p = sys.argv[1]; d = json.load(open(p)); '
                'd["files"] = {}; json.dump(d, open(p, "w"))\' "$HOOKS_DIR/.ai-council-hooks-state.json"\n',
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[manifest-recorded]" in result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    def test_an_installer_that_registers_the_program_through_a_shell_reddens_the_notice(self) -> None:
        """HK-D7: a hook on the program is registered as `command` + `args`, which Claude Code runs with
        no shell. An installer writing the old shell line still installs a hook that works through
        `sh -c` — only the leg that looks for the form without a shell can tell, and it names it."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_installer_that_then_edits_settings(
                'for groups in d["hooks"].values():\n'
                '    for hook in (h for g in groups for h in g["hooks"] if "args" in h):\n'
                '        hook["command"] = " ".join([hook["command"], *hook.pop("args")])',
            )),
        )

        assert result.returncode != 0, result.stdout
        failed = [line for line in result.stdout.splitlines() if "FAIL  hooks-install[" in line]
        assert len(failed) == 1 and "notice-reaches-the-prompt" in failed[0], failed
        assert "a shell line" in failed[0], failed

    @pytest.mark.parametrize(
        ("channel", "cause"),
        [
            (lambda: HooksChannel(carries_builds=False), "carries no build of it"),
            (lambda: HooksChannel(builds_lack=tuple(this_machines_platforms())), "carries no build of it"),
        ],
        ids=["an-archive-from-before-the-program", "an-archive-without-this-platform"],
    )
    def test_an_archive_without_this_machine_s_program_reddens_the_program_and_its_hook(
        self, channel: Any, cause: str,  # noqa: ANN401 — a factory of the channel
    ) -> None:
        """Every hook runs on the program, so the installer refuses a machine it has no working program
        for (HK-D8, HK-3.5) and writes nothing: on the stand that is the archive's defect, and the
        program's own marker reddens with the installer's words. Nothing after the first install can
        run, so it is the only marker that reddens."""
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=channel())

        assert result.returncode != 0, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout
        failed = next(line for line in result.stdout.splitlines() if "FAIL  hooks-install[program-runs]" in line)
        assert cause in failed and "refused" in failed, failed

    def test_an_installer_that_does_not_register_the_status_hook_reddens_only_that(self) -> None:
        """HK-7.4: the person in the session hears what this machine's install is missing through the
        SessionStart hook the install registered; without its registration nobody says it — and only
        this marker reddens."""
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=HooksChannel(
            installer_text=_installer_that_then_edits_settings(
                'for groups in d["hooks"].values():\n'
                '    for g in groups:\n'
                '        g["hooks"] = [h for h in g["hooks"] if h.get("args", [""])[-1] != "install-status"]',
            ),
        ))

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[program-trouble-is-said]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    def test_an_installer_that_installs_without_the_program_reddens_only_that(self) -> None:
        """HK-D8, HK-3.5: a machine the hook program cannot run on is refused, with nothing written.
        The leg installs a second time with `uname -m` naming a platform no build is for; an installer
        that goes on without the program stops at the first step the program does (`install tree`,
        HK-D16) without the refusal's words — and only this marker reddens, naming them."""
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=HooksChannel(installer_text=_mutated_installer(
            '  case "$PROGRAM_STATE" in unavailable*) ;; *) return 0 ;; esac\n', "  return 0\n",
        )))

        assert result.returncode != 0, result.stdout
        marker = "FAIL  hooks-install[program-trouble-is-said]"
        failed = next(line for line in result.stdout.splitlines() if marker in line)
        assert "the refusal does not name the platform and that nothing was installed" in failed, failed
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    @pytest.mark.parametrize(
        "channel",
        [
            # The computer's id cannot be kept, so the report never goes out.
            lambda: HooksChannel(installer_text=_installer_that_first(
                'rm -rf "$HOOKS_DIR/.ai-council-machine-id"; mkdir -p "$HOOKS_DIR/.ai-council-machine-id/x"\n',
            )),
        ],
        ids=["an-installer-that-does-not-report"],
    )
    def test_a_computer_council_was_not_told_about_reddens_only_that(
        self, channel: Any,  # noqa: ANN401 — a factory of the channel
    ) -> None:
        """HK-D11: an install with a key tells Council what it left, so the person's Profile and the
        administrator's System Health show the computer. Without the reporter, or without its call,
        Council knows nothing of it — and only the two markers that read Council's record redden."""
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=channel())

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[machine-reported]" in result.stdout, result.stdout
        assert "FAIL  hooks-install[refused-level-reported]" in result.stdout, result.stdout
        assert "FAIL  hooks-install[unchecked-level-reported]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 3, result.stdout

    @pytest.mark.parametrize(
        "installer",
        [
            # The record names the registry's levels, not the ones the targets confirmed.
            lambda: _installer_that_then_reports(
                'found = subprocess.run([os.environ["PROGRAM"], "agents", "--found"],\n'
                '                       capture_output=True, text=True).stdout\n'
                'levels = {r.split("\\t")[0]: r.split("\\t")[3] for r in found.splitlines() if r}\n'
                'for a in d["agents"]:\n'
                '    a["installed"] = [x for x in levels.get(a["id"], "").split(",") if x and x != "-"]\n'
                '    a["missing"] = [m for m in a["missing"] if ": not installed — " not in m]',
            ),
            # The installer keeps the refusals to itself and finishes: an install that stops
            # half-way would leave the leg nothing to judge, and the knob would test that instead.
            lambda: _installer_that_then(
                'rm -f "$HOOKS_DIR/.ai-council-install-refused"\n"$PROGRAM_DIR/council-hooks" report-machine || true\n',
            ),
        ],
        ids=["levels-from-the-registry", "refusals-not-told"],
    )
    def test_an_install_that_reports_a_refused_level_as_installed_reddens_only_that(
        self, installer: Any,  # noqa: ANN401 — a factory of the installer's text
    ) -> None:
        """Defect 7c651673: Council's record names a level installed only on its target's word, and a
        level the target refused makes the computer one where Council does not fully work."""
        result = _run_smoke(self._completed(), hooks_leg=True,
                            hooks=HooksChannel(installer_text=installer()))

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[refused-level-reported]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    def test_an_install_that_files_a_level_not_checked_live_as_lacking_reddens_only_that(self) -> None:
        """HK-D14: Cursor's hooks are installed from its documentation and never run in a live Cursor.
        Council must hold them as installed and not checked live — filed under what the agent lacks,
        the Machines tab would say "not installed" of hooks that are there."""
        installer = _installer_that_then_reports(
            'for a in d["agents"]:\n'
            '    a["missing"] += ["hooks (not checked live): " + x.split(": ", 1)[1] for x in a["not_checked_live"]]\n'
            '    a["not_checked_live"] = []',
        )
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=HooksChannel(installer_text=installer))

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[unchecked-level-reported]" in result.stdout, result.stdout
        assert "not told Cursor's hooks are not checked live" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    @pytest.mark.parametrize(
        ("build", "red"),
        [
            # The update forgets what the last install left: it cannot tell an agent that appeared or
            # one that left, nor that Council was in one it no longer supports, so the notice names
            # none of them and the gone and the retired agents keep their entries.
            (lambda: _build_around('rm -f "$HOOKS_DIR/.ai-council-install-report.json"\n', ""),
             ("FAIL  hooks-install[update-installs-a-new-agent]", "FAIL  hooks-install[update-clears-a-gone-agent]",
              "FAIL  hooks-install[update-clears-a-retired-agent]")),
            # What changed is done and said here, but never reaches the notice the next prompt prints.
            (lambda: _build_around("", (
                'python3 -c \'import sys; p = sys.argv[1]; keep = [l for l in open(p) if "now also in" not in l '
                'and "no longer on this machine" not in l and "no longer supports" not in l]; '
                'open(p, "w").writelines(keep)\' '
                '"$HOOKS_DIR/.ai-council-update-notice" 2>/dev/null || true\n')),
             ("FAIL  hooks-install[update-installs-a-new-agent]", "FAIL  hooks-install[update-clears-a-gone-agent]",
              "FAIL  hooks-install[update-clears-a-retired-agent]")),
            # An install that redoes only what a first install did not: Claude Code's skill is linked
            # once and never put back, so an update leaves it as an older install left it.
            (lambda: _build_around(*_THE_SKILL_KEPT_AS_IT_WAS),
             ("FAIL  hooks-install[update-reaches-every-agent]",)),
        ],
        ids=["forgets-the-last-install", "no-notice", "an-update-skips-what-was-installed"],
    )
    def test_an_update_that_does_not_follow_the_agents_reddens_only_that(
        self, build: Any, red: tuple[str, ...],  # noqa: ANN401 — a factory of the build's text
    ) -> None:
        """HK-7.6: a self-update runs every found agent's target, installs into one that appeared and
        takes out what one that left had outside its folder — each said in the notice. Since HK-D16 the
        update runs the archive's own build, not the served loader, so the broken program is the
        build: a wrapper that does the real program's install with the mutation around it."""
        result = _run_smoke(self._completed(), hooks_leg=True,
                            hooks=HooksChannel(this_build=build()))

        assert result.returncode != 0, result.stdout
        for failed in red:
            assert failed in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == len(red), result.stdout

    @pytest.mark.parametrize(
        "build",
        [
            # The installer registers Desktop's bridge as before HK-D21: nothing on a computer with
            # Desktop alone ever checks the install against Council.
            lambda: _build_around("", (
                'if [ -f "$HOME/.config/Claude/claude_desktop_config.json" ]; then\n'
                + _python_over("$HOME/.config/Claude/claude_desktop_config.json",
                               'd["mcpServers"]["ai-council"]["args"] = ["mcp-bridge"]')
                + "fi\n")),
            # The bridge is registered with the flag and ignores it: the program the install put in
            # place is one whose `mcp-bridge` drops it (the install places its own copy, so the
            # mutation lands after it).
            lambda: _build_around("", (
                'printf \'#!/bin/sh\\n[ "$1" = mcp-bridge ] && exec "%s" mcp-bridge\\nexec "%s" "$@"\\n\' '
                f'"{council_hooks_program()}" "{council_hooks_program()}" > "$PROGRAM_DIR/council-hooks.mutant"\n'
                'chmod 755 "$PROGRAM_DIR/council-hooks.mutant"\n'
                'mv "$PROGRAM_DIR/council-hooks.mutant" "$PROGRAM_DIR/council-hooks"\n')),
        ],
        ids=["registered-without-the-flag", "a-bridge-that-ignores-it"],
    )
    def test_a_bridge_that_does_not_check_the_install_reddens_only_that(self, build: Any) -> None:  # noqa: ANN401
        """HK-D21: on a computer with Claude Desktop alone, Desktop starting Council's bridge is the one
        moment the install is checked against Council."""
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=HooksChannel(this_build=build()))

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[bridge-keeps-the-install-current]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    def test_an_install_that_drops_the_users_config_before_the_update_reddens_only_that(self) -> None:
        """The merge is the program's (`council-hooks install tree`) and runs only on the person's
        copy it finds: an install that loses that copy is a silent reset of every key the person
        set, which is exactly the class this leg watches. Only the config marker reddens: the
        manifest and the notice do not go through the merger, and the hook file the person edited
        is still copied aside and named."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_mutated_installer(
                '  set -- --archive "$TMP_TAR" --from "$DOWNLOAD_BASE"\n',
                '  set -- --archive "$TMP_TAR" --from "$DOWNLOAD_BASE"\n'
                '  rm -f "$HOOKS_DIR/ai-council-conventions/config.json"\n',
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[user-config-survives]" in result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout

    def test_an_installer_that_preserves_nothing_reddens_the_edit_and_the_notice(self) -> None:
        """The pre-2026-09-14 behaviour: `rm -rf` and not a word.

        NOT exclusive, and stated: the notice is written by the preserve block,
        so with nothing preserved there is no notice for the update-notice hook
        to print, and `notice-reaches-the-prompt` reddens downstream. The first
        marker printed is the attribution; the second is its consequence.
        """
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_mutated_installer(
                # Without the manifest the program cannot tell an edit from an upstream change,
                # so it keeps nothing aside and writes no notice — the pre-2026-09-14 shape.
                '  set -- --archive "$TMP_TAR" --from "$DOWNLOAD_BASE"\n',
                '  set -- --archive "$TMP_TAR" --from "$DOWNLOAD_BASE"\n'
                '  rm -f "$HOOKS_DIR/.ai-council-hooks-state.json"\n',
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[user-edit-kept-and-named]" in result.stdout
        assert "FAIL  hooks-install[notice-reaches-the-prompt]" in result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 2, result.stdout
        assert result.stdout.index("FAIL  hooks-install[user-edit-kept-and-named]") < \
            result.stdout.index("FAIL  hooks-install[notice-reaches-the-prompt]")

    def test_an_archive_without_the_notice_hook_reddens_the_prompt_and_every_hook_after_the_install(self) -> None:
        """The notice is written and nothing ships to print it — the half of the promise that lives in
        the ARCHIVE rather than in the installer. Since HK-4.1 step 1c the install is the archive's
        build's own run, so a build that installs and has no hooks is the defect: the install itself
        holds — the agents named, the computer reported, its levels recorded — and every marker that
        needs a HOOK of the placed program reddens, each line naming its own cause."""
        # Since HK-4.1 step 1c the whole install is this build's own run, which puts the running
        # program in place; the stand-in puts ITSELF there after it, as a build without the hook would.
        stand_in = '#!/bin/sh\n[ "$1" = version ] && { echo council-hooks 0.0.0 stand-in; exit 0; }\n' \
                   f'if [ "$1" = install ]; then \'{council_hooks_program()}\' "$@"; rc=$?\n' \
                   '  case "$2" in --uninstall) ;; --*) [ "$rc" -ne 0 ] || ' \
                   'cp "$0" "${AI_COUNCIL_HOOKS_ROOT:-$HOME/.claude/hooks}/ai-council-bin/council-hooks" ;; esac\n' \
                   '  exit "$rc"; fi\n' \
                   'echo "council-hooks: unknown subcommand" >&2\nexit 1\n'
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(this_build=stand_in),
        )

        assert result.returncode != 0, result.stdout
        # The self-update is a hook of the program since HK-3.1: no update runs.
        for update in ("update-reaches-every-agent", "update-installs-a-new-agent", "update-clears-a-gone-agent",
                       "update-clears-a-retired-agent"):
            assert f"FAIL  hooks-install[{update}]" in result.stdout, result.stdout
        # The prompt hook and the status hook at session start are the program's too.
        assert "FAIL  hooks-install[renders-through-the-origin]" in result.stdout, result.stdout
        assert "FAIL  hooks-install[program-trouble-is-said]" in result.stdout, result.stdout
        # The bridge's check of the install (HK-D21) is a subcommand of the program too.
        assert "FAIL  hooks-install[bridge-keeps-the-install-current]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 8, result.stdout
        failed = next(line for line in result.stdout.splitlines()
                      if "FAIL  hooks-install[notice-reaches-the-prompt]" in line)
        assert "printed no notice" in failed, failed
        assert "PASS  hooks-install[agents-named]" in result.stdout, "control: the install itself held"

    def test_an_uninstall_that_leaves_the_server_reddens_only_the_uninstall(self) -> None:
        """`--uninstall` takes Council out and leaves what is the person's own (HK-7.2). One that
        forgets the MCP server leaves Council registered in the agent: only that marker reddens."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            # The program takes the target out since HK-4.1; the mutated installer puts the user
            # config back as it was before that step, so the server stays where the agent reads it.
            hooks=HooksChannel(installer_text=_mutated_installer(
                _UNINSTALL_STEP,
                '  CLAUDE_USER_CONFIG="${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json"\n'
                '  cp "$CLAUDE_USER_CONFIG" "$CLAUDE_USER_CONFIG.mutation"\n'
                '  set +e\n'
                + _UNINSTALL_STEP
                + '  mv "$CLAUDE_USER_CONFIG.mutation" "$CLAUDE_USER_CONFIG"\n',
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[uninstall-takes-only-its-own]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout
        failed = next(line for line in result.stdout.splitlines()
                      if "FAIL  hooks-install[uninstall-takes-only-its-own]" in line)
        assert "'server': True" in failed, failed

    def test_an_install_that_does_not_name_the_agents_it_found_reddens_only_that(self) -> None:
        """The install names the agents it found from the program's registry, and what it put into each
        (HK-7.1). One whose list never reaches the person installs exactly as before — Council's
        records hold — so only the marker that reads the list reddens."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_mutated_installer(
                _THE_INSTALL, _THE_INSTALL[:-1] + " | sed '/^Agents on this machine/,/^$/d'\n",
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[agents-named]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  hooks-install[") == 1, result.stdout


class TestTheServiceUsersWiring:
    """`wiring[...]` in section 16p: what an installation does for the service user, by its own helper
    and the real installer, with the gateway and `/mcp` as the judges."""

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_a_key_the_gateway_refuses_reddens_installed_and_the_key_is_still_revoked(self) -> None:
        """`install-hooks.sh` asks the gateway first and installs nothing on a refused key, so that is
        what the check names here. A stored key refused later is `TestTheCheck`'s. The hooks markers
        that install with a key the leg mints redden too, as consequences: an install that installed
        nothing told Council about no computer and left Claude Desktop no bridge to start."""
        channel = HooksChannel(key_refused=True)
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=channel)

        assert result.returncode != 0, result.stdout
        assert "FAIL  wiring[installed]" in result.stdout, result.stdout
        assert "no API key in" in result.stdout, result.stdout
        failed = sorted(re.findall(r"FAIL  hooks-install\[([a-z-]+)\]", result.stdout))
        assert failed == [
            "bridge-keeps-the-install-current", "machine-reported", "refused-level-reported",
            "unchecked-level-reported",
        ], result.stdout
        assert "the install left no .ai-council-machine-id" in result.stdout, result.stdout
        assert channel.keys == {}, "a failed run must not leave its key behind"

    def test_an_mcp_server_that_does_not_answer_reddens_installed(self) -> None:
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=HooksChannel(mcp_code=502))

        assert result.returncode != 0, result.stdout
        assert "FAIL  wiring[installed]" in result.stdout, result.stdout
        assert "did not answer" in result.stdout

    def test_a_rerun_that_restores_nothing_reddens_only_restored(self) -> None:
        """The first run wires; the rerun, which is what `--upgrade` and `--wire-claude` are, does not."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_mutated_installer(
                'set -eu\n',
                'set -eu\n'
                'case "$HOME" in */wired) [ ! -f "$HOME/.claude/settings.json" ] || exit 0 ;; esac\n',
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "PASS  wiring[installed]" in result.stdout, result.stdout
        assert "FAIL  wiring[restored]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  ") == 1, result.stdout


class TestAnInstalledHookRendersThroughTheOrigin:
    """`hooks-install[renders-through-the-origin]` in section 16p (HK-1.2): what the hooks say is
    rendered by mcp-server under `<MCP endpoint>/hooks/`, and a remote machine reaches it only through
    the origin it installed from — at the endpoint the installer wrote into the hooks' env, through
    nginx's `/mcp/hooks/` location. The installed prompt hook is run with that env; the packaged
    `mcp_url` is pointed at a dead port first, so no other address can answer for it.

    Each arm turns ONLY this marker red: the wiring check judges the key and `/mcp`, not the routes
    under it, and the install itself succeeds either way."""

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_an_installer_that_does_not_tell_the_hooks_the_endpoint_reddens_it(self) -> None:
        """The installer as it stood before HK-1.2 step 1 (defect 59d1c962): the MCP endpoint went to
        the bridge's registration only, and a hook fell back to the packaged `localhost:8090`."""
        result = _run_smoke(
            self._completed(), hooks_leg=True,
            hooks=HooksChannel(installer_text=_installer_that_then_edits_settings(
                'd.get("env", {}).pop("AI_COUNCIL_MCP_URL", None)',
            )),
        )

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[renders-through-the-origin]" in result.stdout, result.stdout
        assert "PASS  wiring[installed]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  ") == 1, result.stdout

    def test_an_origin_that_does_not_proxy_the_hook_routes_reddens_it(self) -> None:
        """nginx without `location ^~ /mcp/hooks/` answers the UI's index page with 200, which is
        neither a render nor a refusal the hook could name."""
        result = _run_smoke(self._completed(), hooks_leg=True, hooks=HooksChannel(hook_routes_proxied=False))

        assert result.returncode != 0, result.stdout
        assert "FAIL  hooks-install[renders-through-the-origin]" in result.stdout, result.stdout
        assert result.stdout.count("FAIL  ") == 1, result.stdout

    def test_the_answers_this_stand_in_gives_are_the_gateways(self) -> None:
        """Hand-written answers cannot contradict the helper reading them, so the fields are read off
        the gateway's own models: what mints, what lists, and what the helper reads of each."""
        from api_gateway.routes.profile import ApiKeyCreatedResponse, ApiKeyResponse  # noqa: PLC0415

        assert {"id", "name", "key_prefix", "raw_key"} <= set(ApiKeyCreatedResponse.model_fields)
        assert {"id", "name", "key_prefix", "is_active"} <= set(ApiKeyResponse.model_fields)


class TestAFileThatReachesTheGraphAndLeavesIt:
    """Section 16r: the graph follows the code, or the reanalysis is theatre.

    Production, 2026-09-14: 52 per-file reanalyses of 52 failed while the gateway
    answered 202 to every one. The request kept being ACCEPTED and the graph
    stopped following the code — so a check on the POST alone would have reported
    a healthy product throughout. That is why the leg has three markers and not
    one, and why each test below asserts WHERE the red appears: a mutation caught
    by a neighbouring assertion reads exactly like a kill.

    The stub answers the search from the DISK, which is the one input on which a
    broken build differs from a working one — a constant answer could not tell
    "appeared" from "never left".
    """

    def _fixture(self, tmp_path: Path) -> Path:
        root = tmp_path / "analysed"
        (root / "inventory").mkdir(parents=True)
        return root

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes(self, tmp_path: Path) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(
            self._completed(), reanalyze_leg=True, reanalyze_root=self._fixture(tmp_path),
        )

        assert result.returncode == 0, result.stdout
        assert "PASS  reanalyze[accepted]" in result.stdout
        assert "PASS  reanalyze[appears]" in result.stdout
        assert "PASS  reanalyze[disappears]" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_refused_request_fails_on_the_accepted_half_only(self, tmp_path: Path) -> None:
        """The gateway declines the call the hook makes. Nothing downstream runs."""
        result = _run_smoke(
            self._completed(),
            reanalyze_leg=True,
            reanalyze_root=self._fixture(tmp_path),
            reanalyze_accept_code=500,
            reanalyze_accept_status="error",
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  reanalyze[accepted]" in result.stdout
        # The leg stops there by design — the two later promises were never tested,
        # so they must not be reported either way.
        assert "reanalyze[appears]" not in result.stdout
        assert "reanalyze[disappears]" not in result.stdout

    def test_a_graph_that_never_gains_the_class_fails_on_the_appears_half_only(
        self, tmp_path: Path,
    ) -> None:
        """The production shape: the request is taken, and the work behind it fails."""
        result = _run_smoke(
            self._completed(),
            reanalyze_leg=True,
            reanalyze_root=self._fixture(tmp_path),
            reanalyze_never_appears=True,
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  reanalyze[appears]" in result.stdout
        assert "PASS  reanalyze[accepted]" in result.stdout
        assert "FAIL  reanalyze[accepted]" not in result.stdout
        assert "FAIL  reanalyze[disappears]" not in result.stdout

    def test_a_class_that_outlives_its_file_fails_on_the_disappears_half_only(
        self, tmp_path: Path,
    ) -> None:
        """The other direction, and it is not symmetric with the first.

        A graph that only ever ADDS looks healthy to every check that asks whether
        new code arrived. The deletion half is the one that catches a reanalysis
        which never removes what the file no longer defines.
        """
        result = _run_smoke(
            self._completed(),
            reanalyze_leg=True,
            reanalyze_root=self._fixture(tmp_path),
            reanalyze_never_disappears=True,
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  reanalyze[disappears]" in result.stdout
        assert "PASS  reanalyze[appears]" in result.stdout
        assert "FAIL  reanalyze[appears]" not in result.stdout
        assert "FAIL  reanalyze[accepted]" not in result.stdout


class TestOneRequestIsOneTraceAcrossServices:
    """Section 16t: a request leaves one trace, and that trace crosses the gRPC hop.

    Production, 2026-09-15: no service had ever started tracing, and nothing said so — a
    service that does not trace answers every request exactly like one that does. So the leg
    asks Jaeger for a trace whose id the leg itself minted, and each test below asserts WHERE
    the red lands: a mutation caught by a neighbouring assertion reads exactly like a kill.

    The stub builds the trace from the `traceparent` the search actually carried, so a leg
    that stopped sending it would be told "trace not found" here, as Jaeger would tell it.
    """

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed(), tracing_leg=True)

        assert result.returncode == 0, result.stdout
        assert "PASS  tracing[collector-answers]" in result.stdout
        assert "PASS  tracing[request-is-traced]" in result.stdout
        assert "PASS  tracing[crosses-a-hop]: one request, spans of api-gateway,vector-service" in result.stdout
        assert "0 failed" in result.stdout

    def test_a_collector_that_does_not_answer_fails_on_that_marker_only(self) -> None:
        """Nothing below it can be asked, so nothing below it may be reported either way."""
        result = _run_smoke(self._completed(), tracing_leg=True, tracing_jaeger_down=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  tracing[collector-answers]" in result.stdout
        assert "tracing[request-is-traced]" not in result.stdout
        assert "tracing[crosses-a-hop]" not in result.stdout

    def test_a_page_that_answers_200_is_not_taken_for_a_collector(self) -> None:
        """A UI in front of the port answers every path with its index page, and 200. Read by
        status alone that is a collector, and the missing trace would then be blamed on the stack."""
        result = _run_smoke(self._completed(), tracing_leg=True, tracing_jaeger_is_a_web_page=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  tracing[collector-answers]" in result.stdout
        assert "tracing[request-is-traced]" not in result.stdout

    def test_a_request_that_leaves_no_trace_fails_on_the_trace_only(self) -> None:
        """The production shape of 2026-09-15: every answer healthy, and Jaeger empty."""
        result = _run_smoke(self._completed(), tracing_leg=True, tracing_trace_never_arrives=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  tracing[request-is-traced]" in result.stdout
        assert "PASS  tracing[collector-answers]" in result.stdout
        assert "tracing[crosses-a-hop]" not in result.stdout

    def test_a_trace_that_stops_at_the_gateway_fails_on_the_hop_only(self) -> None:
        """The gateway traces, and the service behind it starts a trace of its own — or none."""
        result = _run_smoke(self._completed(), tracing_leg=True, tracing_stops_at_gateway=True)

        assert result.returncode == 1, result.stdout
        assert "FAIL  tracing[crosses-a-hop]" in result.stdout
        assert "PASS  tracing[request-is-traced]" in result.stdout
        assert "FAIL  tracing[collector-answers]" not in result.stdout


class TestATagAndTheBranchWindowReachTheReader:
    """Section 16k, the promises ADR-132 and ADR-133 made on 2026-09-23.

    Both were reported by agents on production before they were fixed: `list_knowledge(tags=
    "ретро,…")` came back empty with nothing said, because a Cyrillic tag had been stored as
    `\\u0440…` since tags existed; and a write refused as "Branch unknown" could not say when the
    reading that blocked it would age out, because the lookup never carried its window. Each
    knob below reproduces one of those, and must redden its own marker only.
    """

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes(self) -> None:
        """The control. Without it every failure below could come from anywhere."""
        result = _run_smoke(self._completed())

        assert result.returncode == 0, result.stdout
        assert "PASS  knowledge-read[tag-finds-its-entry]" in result.stdout
        assert "PASS  knowledge-read[absent-tag-is-named]" in result.stdout
        assert "PASS  knowledge-read[lookup-names-its-window]" in result.stdout

    def test_a_filter_blind_to_another_alphabet_reddens_the_tag_only(self) -> None:
        """The product before ADR-133: the entry carries the tag, and the filter cannot see it."""
        result = _run_smoke(self._completed(), knowledge_tag_filter_misses_cyrillic=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[tag-finds-its-entry]" in result.stdout
        assert "PASS  knowledge-read[absent-tag-is-named]" in result.stdout
        assert "PASS  knowledge-read[same-entry]" in result.stdout

    def test_a_signpost_the_gateway_drops_reddens_the_absent_tag_only(self) -> None:
        """graph-service names the tag nobody carries; a model that did not declare the key
        would drop it, and the listing would again be silent about why it is short."""
        result = _run_smoke(self._completed(), knowledge_tags_unmatched_dropped=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[absent-tag-is-named]" in result.stdout
        assert "PASS  knowledge-read[tag-finds-its-entry]" in result.stdout

    def test_a_lookup_without_its_window_reddens_the_window_only(self) -> None:
        """A refusal that says "wait for the reading to age out" has nothing to wait by."""
        result = _run_smoke(self._completed(), session_branch_window_dropped=True)

        assert result.returncode != 0, result.stdout
        assert "FAIL  knowledge-read[lookup-names-its-window]" in result.stdout
        assert "PASS  knowledge-read[tag-finds-its-entry]" in result.stdout
        assert "PASS  knowledge-read[absent-tag-is-named]" in result.stdout


class TestAnEntryWrittenBeforeItsFileIsReachedByIt:
    """Section 16r, the follow-up to ADR-134 found on the stand on 2026-09-23.

    The incremental linker (per-file reanalysis -> `link_knowledge_for_entities`) refused every
    pattern whose STORED verdict was `no_match`. An entry written before its file existed — in
    advance, or about a file that arrived by a merge — stored exactly that, so the new file never
    received it until the next full analysis. The leg writes the entry FIRST, then the file, and
    asks the entry about its anchor after the reanalysis.
    """

    def _fixture(self, tmp_path: Path) -> Path:
        root = tmp_path / "analysed"
        (root / "inventory").mkdir(parents=True)
        return root

    def _completed(self) -> AnalysisScript:
        return AnalysisScript([_reply("COMPLETED", 100)])

    def test_the_live_shape_passes(self, tmp_path: Path) -> None:
        """The control. Without it the failure below could come from anywhere."""
        result = _run_smoke(
            self._completed(), reanalyze_leg=True, reanalyze_root=self._fixture(tmp_path),
        )

        assert result.returncode == 0, result.stdout
        assert "PASS  reanalyze[waiting-entry-linked]" in result.stdout
        assert "PASS  reanalyze[appears]" in result.stdout
        assert "PASS  reanalyze[disappears]" in result.stdout

    def test_a_linker_that_refuses_a_stored_no_match_reddens_that_marker_only(
        self, tmp_path: Path,
    ) -> None:
        """The product before the follow-up: the file reaches the graph, the entry does not."""
        result = _run_smoke(
            self._completed(),
            reanalyze_leg=True,
            reanalyze_root=self._fixture(tmp_path),
            reanalyze_waiting_entry_stays_unlinked=True,
        )

        assert result.returncode == 1, result.stdout
        assert "FAIL  reanalyze[waiting-entry-linked]" in result.stdout
        assert "PASS  reanalyze[appears]" in result.stdout
        assert "PASS  reanalyze[disappears]" in result.stdout


def test_the_stand_ins_import_run_is_the_gateways_shape() -> None:
    """The stand-in answers what the gateway's schema says a run is — read off the schema, so a
    field the product adds or renames shows here rather than as a leg reading a key nobody sends."""
    from api_gateway.schemas.knowledge_import import KnowledgeImportRunSchema

    declared = {
        f.serialization_alias or f.alias or name for name, f in KnowledgeImportRunSchema.model_fields.items()
    }
    assert set(_import_run("r", "RUNNING", None)) == declared
