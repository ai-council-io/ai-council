"""A sweep statement pinned to an index keeps its plan whatever the store's statistics say (KR-22,
ADR-195).

What it does not see, first: a subject with neither a ceiling nor a count of the rows its seek finds (`ceiling`,
`head_rows`) passes a seek of the right index over a range that holds other projects' rows or a window's history —
the hint, the scan's ban and the rows of the answer are all met (KR-40, mutation m7b of part 0). Of the subjects
pinned before KR-40's windows only the two reads of every line (KR-31) and the two listings to pair carry a ceiling;
the others carry neither, and their statements did not change. A read of branches that names no project and that
no index can serve — `anchors:discard-task` looks by a task id on the edge, measured at under 2 million store
accesses a day and left as it is (KR-34, `knowledge/note/a94c5ff1e56e482a8d99f16b1bee88f7`). A sweep statement whose
plan floats and that nobody pinned — the work counter of the volume tests finds that one (`hits_beyond` of a single
statement with the same statements); a store with the named index missing — the hint then becomes a notification and
the statement runs unindexed (`dbms.cypher.hints_error` is false; the conftest bootstrap builds the production
schema); and the plan inside any other statement past its start: the queue's due read holds the same expression and
planned it from the line on the stand too (2.2 million accesses for 50 requests), and is held by the expression's
form — the replacing position is reachable from the replaced one only — not by a plan this gate reads. Nor where, or
how many, `CacheProperties` the plan that ran holds: no hint reaches that operator, so the plan held on the empty
sample is compared to the one that ran without it, and a difference only there is said (`CachedElsewhere`), not red
(KR-70); its cost is still judged by the accesses of the plan that ran.

The knowledge-review sweep issues two statements whose plan once followed the statistics Neo4j keeps
of its indexes — which it resamples in the background, on a clock of its own — rather than the shape
of the statement (2026-10-28, the work counter of KR-21, ten times the largest volume):

- `claim-reviews:replaced-from` read every position for every position when the statistics were
  stale: 6.3 million store accesses where a seek costs about 12 600;
- `claim-reviews:raise` searched the requests already raised in its own transaction by scanning them
  for every row of every batch: 3.9 million accesses where a seek costs about 70 000;
- `claim-reviews:close-out-of-scope` found a project's pending requests by a seek of the queue's
  `(project_id, status)` index in one run and by a scan of the whole index with a filter in the next —
  in the test world one access more per request, on an installation every request of every project
  read on every project's pass.

Each is pinned with `USING INDEX SEEK` — not a plain `USING INDEX`, which a planner may honour by
scanning the whole index with a filter (ADR-117 amendment 2026-10-24). This gate runs each pinned
statement on the ten-times world of the sweep's volume test (its own builders, not a copy) in two
states of the statistics:

1. the plan made while the store was empty — the statement planned before the world was built, and run
   on the world with `CYPHER replan=skip`, which runs the cached plan as it stands: the state the defects
   were seen in. A wiped store whose index still holds a sample over rows has that index resampled by force
   before anything is planned, and the rescue is said (`RescuedRefusal`); a sample still over rows after
   `RESAMPLE_WITHIN_S` is a refusal to judge, and red (KR-70);
2. after `db.prepareForReplanning()` — every index resampled, the plan cache cleared.

In both it requires the plan to seek the named index, the stale plan to cost at most twice the fresh
one, and the same answer. A raise runs as the sweep issues it — in batches of `RAISE_STATEMENT_ROWS`
inside ONE write transaction, the cost summed over the batches; one batch alone would never meet the
requests its own transaction raised before it. Both states are rolled back, so each meets the same
world.

The population is the source's: every statement constant of the modules `TAGGED` names, carrying that
module's tag and `USING INDEX SEEK` — and the
ones named here must be among them, so a hint taken out fails here by name, and a statement pinned later
joins the gate (and fails until it says how it runs).

A plan INSIDE a statement past its pinned start is judged where a subject names the operator it must
not hold (KR-25). The close-out's `dismissed_on_line` asked whether a position was replaced by walking
every position of the line from the line, for every request: 116 million store accesses for 2 354
requests on the stand (2026-10-29), while the ten-times world of KR-22 planned it from the position
(80 389). Inside the subquery the planner does not know the line is a line: it estimates the walk
from it as the store's `CLAIMED_ON` edges over every node of the store, and on an installation's
store — 7.2 million nodes for 10 619 positions — that is a fraction of a row. The number of lines does
not move it (13 180 empty lines beside the world: planned from the position); the size of the store
does (from the position with 600 000 other nodes, from the line with a million). The close-out's world
therefore holds the other projects' code in the stand's proportion and a replaced position as often
as the stand has one, and the gate forbids the walk from the line. Inside the close-out's CASE the
subquery is a nested plan PROFILE does not draw — its accesses are charged to the projection — so it
is judged drawn: the statement's own expression as a WHERE after its own head.

A statement no index could serve joins the gate with the index the product gave it (KR-26). `branches:visible`,
the walk of the lines a reader sees, opened by reading every branch of every project to find one — the fqn
index cannot serve a reader who named no repository: 26 445 store accesses a call for 3 rows on the stand
(2026-10-29), 13 170 of them the scan, growing with the installation rather than the reader's project, on
every read past the 30-second reachability cache and every pass of every project's sweep. Its world holds
another project's lines under the very names the world's lines carry, so a scan has something to read that
a seek does not. It runs on the schema the product's own bootstrap builds (`_ensure_indexes`), so the hint
without its index fails here by plan rather than passing as a notification nobody reads.

A form that floats past every seek is held by what the statement reads (KR-26). The close-out's plan, on
one code and one store, now and then carried a `CacheProperties r.line_fqn, r.entry_fqn` over its first
lookup that no lookup used: 88 201 store accesses against 83 161, one count in 26, and never in this gate's
own world. So the judge is shown that plan as a known answer, the head is required to read the request's
properties once into a map, and the live gate forbids the operator in both states of the statistics.

A read of every line of a project names no line, so the index of KR-26 cannot serve it as written (KR-31): with
nothing on the index's second property the plan read every branch of the installation, and the two reads asking
for a repository's base read them again for every line of the project — `branches:list` 2 354 096 store accesses
a call on the stand for 87 rows, 1 151 706 of them that second scan (2026-11-02). Each now seeks the project's
branches by saying a line has a name, and the base is read once, not per line. These reads share one world, as
they would one store; beside the project's lines it holds another project's under the same names, and three
repositories with a base each. A form that seeks and is still quadratic passes a plan check, so the two reads
of every line are held by a ceiling taken from their form as well: so much per line, whatever the world's size.
Quadratic at this volume means most of an hour for four runs, so a read whose plan already holds what it must not
is named without being run, and the rest run under a bound of time that only says "not linear".

A read that names its project only on the entry starts from the entries (KR-34). The code task's pool of the
reviewer's measurement (`knowledge-review-calibration:code-holds`) named the project on the entry, and the planner
started from the other end — every branch of the installation and every position on it, the project filtered last:
211 871 store accesses a draw on the stand for 240 rows (2026-11-09), and a draw on every pass of every reviewed
project without a set. It now seeks the project's entries by the `(project_id, content_hash)` index the product
builds. Its world is the calibration's ten-times base by that test's own builders, beside the lines of KR-16 and
another project whose entries hold positions of the very same shape on its own lines — so a read that lost the
project answers with them, which the world's builder asks for and refuses.

The count of a project's positions whose check holds code never compared starts from the project's lines (KR-37):
the live count of every project's (`claim-review-queue:checks-pending`) read every branch and position of the
stand once a minute — no index takes the `CONTAINS` over the fingerprints whole, values past 32 000 characters are
refused — so the sweep's completion counts its own project's from their lines and writes the number on the
project's review state (`claim-measuring:still-pending`, one of the reads of a project's lines), and the health
reads that. The listing of the positions the pass completes (`claim-measuring:pending`) found the same lines by
reading every node of the project, `Entity(project_id)` — 303 339 store accesses for ai_council against 6 916
(2026-11-10, KR-38) — and is now one of those reads too.

A lookup of a project's requests names the project and nothing else of the index it can use (KR-38). The health
read — panel 07, and `/metrics` once a minute — counted each project's day (`claim-review-queue:spent`) and the
agreement of its held-out carries (`claim-carry:agreement`) by reading every request of the installation for every
project: 3 080 495 and 2 377 315 store accesses a read on the stand, for 49 and 41 projects (2026-11-10), about 6.5
billion a day. Not the subquery's doing: requests have no index of the project alone, and the planner takes the
`(project_id, status)` one only when the status is spoken of — as `Branch(project_id, name)` of KR-31. So each
lookup says a request has a status, which every request and probe has from the statement that creates it, and pins
the seek. Their world holds ten times the largest project's requests and probes, in every status, beside another
project's and a project with none, and its builder asks each statement for the answer known by construction — a
lookup that lost its project counts the installation's.

The listing of a project's entries to pair is two statements (KR-40). One statement that took its lines through a
parameter — every active line, or the ones a pass served — could seek an index for neither and read the lines of
the installation or the nodes of the project, as the planner chose. `claim-reviews:to-pair` seeks the project's
lines as the reads above do; `claim-reviews:to-pair-served` seeks each line named by its fqn. Their world is asked
for a project of a few hundred lines beside one holding ten times the largest project's, with an entry never
compared on each of its first lines — and, among the lines named, one of the other project's, which must answer
nothing. A head that seeks the index over a range holding every project answers the same in that world, so each
listing is also held under as many store accesses as the larger project has lines.

The requirement coverage report read a project's test files by reading every `:File` of the installation (KR-51):
`requirement-coverage:tests` named the project and nothing of the `(project_id, path)` index, so the planner scanned
the label — 602 383 files for 5 393, 1 220 078 store accesses and 10.5 s of the report's 13–14 on the stand
(2026-11-17). It now says a file has a path — every writer of a `:File` sets one beside its extension — and pins the
seek. Its world is that test's own ten times the largest project's files, beside as many of another project. The
report's two reads of a project's entries (`requirement-coverage:requirements`, `requirement-coverage:items`) and the
writer's lookup of a requirement number's holders (`knowledge:requirement-number-holders`) named the project and
nothing of the `(project_id, content_hash)` index: the label of every entry of the installation, or its fqn index,
was read for one project's — 77 282, 81 166 and 76 665 store accesses on the stand. Each now says an entry has a
hash, which every writer gives it, and pins the seek; their world is ten times every entry one project stores, the
spec among them, beside as many of another project, and the seek must find the project's entries and no more.
The narrow read of a project's entries for their titles (`knowledge:titles`, KR-54) is born that way, on that world:
the listing's selection over the same seek, its answer one record.

The health read's windows are each sought by their own time (KR-40, part 2). Panel 07 and `/metrics` read the
week's raises, closings, answers and journal, the day's spending and a project's newest held-out answers; nine
statements found them by status or project and cut the window with a filter, 469 412 store accesses a read on the
stand for windows a fifteenth of that (2026-11-12) — and requests are never deleted. The six counts of a week are
judged together on one world, a week of an installation with ten times its history behind it
(`tests/integration/test_the_review_health_costs_the_same_whatever_its_history_neo4j.py`), each asked with the
parameters the health read gives it; every one must find, by its seek, the rows of its window. The day's spending and
the carry's agreement keep the world of KR-38, written as the writers leave a request; the agreement is held to the
newest of each project's held-out answers.

The plan made on an empty index sample is not always one plan (KR-59, `TIE_ENTRY`). A seek expected to find no rows
costs the planner what a union of three such seeks costs, so where a disjunction stands beside a statement's seek the
pick follows the server and the very name of the variable: `requirement-coverage:items` took the union in one run of
this file in two — 187 350 rows sought where its window holds 62 450. And a cached plan older than ten seconds is made
again from whatever the background sampling left, so the first state ran the empty sample's plan only when the world
was built faster than that. So each statement is planned in `SPELLINGS` spellings while its seek is expected to find
under a row (no rows where the seek is of one value, 0.03 where it is of a range); every form the planner gave is run
on the world on that very plan, one spelling for each, and judged as the statement is. `ITEMS_THAT_TIED` stays as the
known answer. What this does not see: a tie none of the spellings takes on the server the gate runs on, and a sample
taken of a store neither empty nor the world's.

The name that decides a tie is the variable the tie stands over, not the first hint's (KR-62). `claim-review-queue:
spent` read the probes beside a disjunction over their own properties, and renaming only the requests' variable gave
all 24 spellings one form — the union of two seeks on one server, one seek on another — and the gate passed both: the
head it checks is the same in each, and the union cost 17 % more. So a spelling renames every variable an index hint
names, and no plan may hold a union its statement does not ask for in its text. `SPENT_THAT_TIED` is the second known
answer. And a statement whose world it answers no rows on is red: its plan is judged on work it never had to do.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
import time
import warnings
from collections import Counter
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from itertools import chain
from typing import TYPE_CHECKING, Any, LiteralString, cast
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_shared.agent_job_contract import KNOWLEDGE_REVIEW_TASK_CODE, KNOWLEDGE_REVIEW_TASK_PAIR, TIER_MEASURED
from ai_council_shared.knowledge_review import ENTRY_MAX_CHARS
from ai_council_shared.requirements import MARKED_EXTENSIONS, REQUIREMENTS_NAMED_RULE
from graph_service.domain import (
    anchor_points,
    anchors,
    branches,
    claim_application,
    claim_carry,
    claim_measuring,
    claim_pairs,
    claim_review_calibration,
    claim_review_fixtures,
    claim_review_queue,
    claim_reviews,
    line_cutoffs,
    reader_bases,
    requirement_coverage,
)
from graph_service.domain.anchors import (
    ANCHOR_ANCHORED,
    ANCHOR_PENDING,
    COMPLETE_ANCHORS_WITH_TIPS,
    STALE_ANCHORS,
    BranchAnchor,
    anchor_entry,
)
from graph_service.domain.branches import (
    BRANCH_LABEL,
    BRANCH_STATUS_ACTIVE,
    BRANCH_STATUS_DELETED,
    DEFAULT_BRANCHES,
    EXISTING_BRANCHES,
    GET_OVERLAY_SHA,
    LIST_BRANCHES,
    PARENT_EDGES,
    STALE_OVERLAYS,
    VISIBLE_BRANCHES,
    BranchSpec,
    branch_fqn,
    sync_branches,
)
from graph_service.domain.claim_application import (
    NAMED_VERDICTS_CYPHER,
    OPEN_COUNT_CYPHER,
    VERDICTS_CYPHER,
    verdicts_params,
)
from graph_service.domain.claim_carry import (
    CARRY_AGREEMENT_CYPHER,
    CARRY_AGREEMENT_WINDOW,
    CARRY_CARRIED,
    CARRY_HOLDOUT,
)
from graph_service.domain.claim_confirm import CAUSE_NO_FILE_CHANGED
from graph_service.domain.claim_line_text import ReviewLine
from graph_service.domain.claim_measure import UNKNOWN_IN_JSON
from graph_service.domain.claim_measuring import PENDING_CHECKS_PER_PASS, PENDING_CYPHER, STILL_PENDING_CYPHER
from graph_service.domain.claim_pairs import (
    TO_PAIR_CYPHER,
    TO_PAIR_SERVED_CYPHER,
    to_pair_params,
)
from graph_service.domain.claim_review_calibration import CODE_HOLDS_CYPHER, CODE_HOLDS_SCAN, code_holds_params
from graph_service.domain.claim_review_fixtures import DEFAULT_LINES_CYPHER
from graph_service.domain.claim_review_queue import (
    APPLICATION_STOCK,
    APPLICATIONS_CYPHER,
    CARRIED_CYPHER,
    CHECKS_MEASURED_CYPHER,
    COMPARISON_LABEL,
    HEALTH_ROWS_CYPHER,
    LINES_CLOSED_CYPHER,
    PROBE_LABEL,
    RAISED_BY_REASON_CYPHER,
    RAISES_CLOSED_CYPHER,
    SPENT_CYPHER,
    knowledge_review_health,
)
from graph_service.domain.claim_reviews import (
    APPLICATION_APPLIED,
    APPLICATION_HELD,
    APPLICATION_MISMATCHED,
    APPLICATION_REFUSED,
    APPLICATION_SUPERSEDED,
    CAUSE_LINE_INACTIVE_OPENS,
    CLOSE_OUT_OF_SCOPE_CYPHER,
    OVERSIZED_CYPHER,
    PAIR_ENTRIES_PER_LISTING,
    RAISE_CYPHER,
    RAISE_STATEMENT_ROWS,
    REASON_CODE_CHANGED,
    REASON_NEVER_CHECKED,
    REPLACED_FROM_CYPHER,
    REQUEST_ANSWERED,
    REQUEST_COULD_NOT_REVIEW,
    REQUEST_FAILED,
    REQUEST_LABEL,
    REQUEST_LEASED,
    REQUEST_OBSOLETE,
    REQUEST_PENDING,
    RequestSpec,
    _close_out_of_scope_params,
    _oversized_params,
    _request_props,
    dismissed_on_line,
    request_fqn,
)
from graph_service.domain.claims import (
    CLAIM_LABEL,
    DELTA_LABEL,
    ClaimContent,
    ClaimOp,
    CodeCheck,
    Supersession,
    apply_claim_delta,
    claim_fqn_for,
)
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.domain.knowledge import listing as knowledge_listing
from graph_service.domain.knowledge import rows as knowledge_rows
from graph_service.domain.line_journal import LINE_TIP_LABEL
from graph_service.domain.visibility import ReadScope
from graph_service.repository import Neo4jRepository, with_reading_posture
from neo4j import AsyncGraphDatabase
from neo4j.exceptions import Neo4jError

from tests.integration.test_a_calibration_at_ten_times_the_largest_base_neo4j import DECLARED as BASE_DECLARED
from tests.integration.test_a_calibration_at_ten_times_the_largest_base_neo4j import ENTRIES as BASE_ENTRIES
from tests.integration.test_a_calibration_at_ten_times_the_largest_base_neo4j import PID as BASE_PID
from tests.integration.test_a_calibration_at_ten_times_the_largest_base_neo4j import _code, _entries
from tests.integration.test_requirement_coverage_neo4j import (
    TEN_TIMES_FILES,
    files_holding_no_mark,
    ten_times_the_largest_base,
    ten_times_the_largest_files,
    ten_times_the_largest_spec,
)
from tests.integration.test_the_review_health_costs_the_same_whatever_its_history_neo4j import (
    HEALTH_NOW,
    SINCE,
    history_deltas,
    history_requests,
    lay_down_the_history,
    lay_down_the_week,
    week_deltas,
    week_requests,
)
from tests.integration.test_the_review_sweep_at_ten_times_the_largest_volume_neo4j import (
    LINES,
    PID,
    POSITIONS,
    REPO,
    _carry_world,
    _feature,
    _lines_world,
    _pending_world,
)
from tests.knowledge_modules import knowledge_modules
from tests.neo4j_work import db_hits, plan_operators, statement_name, unrecognized_tokens
from tests.scale_profile import (
    HEADROOM,
    KNOWLEDGE_ENTRIES_STORED_LARGEST,
    OVERSIZED_ENTRIES_LARGEST,
    REQUIREMENT_ITEMS_LARGEST,
    REQUIREMENTS_LARGEST,
    REVIEW_PROBES_LARGEST,
    REVIEW_REQUESTS_LARGEST,
)

if TYPE_CHECKING:
    from neo4j import AsyncDriver
    from testcontainers.community.neo4j import Neo4jContainer

# No `asyncio` mark: the project runs pytest-asyncio in auto mode, and the mark on the module also landed on
# the gate's synchronous tests, each a PytestWarning.
pytestmark = [pytest.mark.integration, pytest.mark.requirement("R-KR-42")]

#: The tag line a pinned statement carries, by the module holding it.
TAGGED = (
    (claim_reviews, "// claim-reviews:"), (claim_pairs, "// claim-reviews:"), (branches, "// branches:"),
    (anchors, "// anchors:"),
    (anchor_points, "// anchor-points:"), (line_cutoffs, "// line-cutoffs:"), (reader_bases, "// reader-bases:"),
    (claim_review_fixtures, "// knowledge-review-fixtures:"),
    # Every module of the knowledge package (RF-2.6): a tagged statement moved to a sibling is still judged.
    *((module, "// knowledge:") for module in knowledge_modules()),
    (claim_review_calibration, "// knowledge-review-calibration:"), (claim_measuring, "// claim-measuring:"),
    (claim_review_queue, "// claim-review-queue:"), (claim_carry, "// claim-carry:"),
    (claim_application, "// claim-application:"), (requirement_coverage, "// requirement-coverage:"),
)
#: The reads of a project's lines that name no line (KR-31) — judged together, on one world.
LINES_OF_A_PROJECT: tuple[str, ...] = (
    "branches:list", "branches:stale-overlays", "branches:defaults", "branches:existing",
    "branches:parent-edges", "branches:get-overlay-sha", "anchors:stale-incarnation",
    "anchors:complete-with-tips", "knowledge-review-fixtures:default-lines", "knowledge:branch-overlays",
    "claim-measuring:still-pending", "claim-measuring:pending", "anchor-points:migrate", "anchor-points:settle",
    "anchor-points:unplaced", "line-cutoffs:forks", "line-cutoffs:merges", "reader-bases:unsettled",
)
#: What the cutoffs' listings answer on the world of the lines: forks of its live branches to their ancestors
#: and merges into its lines that no journal places yet (BR-3.2), counted on that world.
#: The world's live lines outnumber what one listing carries, so the forks' answer is the listing's limit.
LINE_CUTOFF_FORKS = line_cutoffs.CUTOFFS_LIMIT
LINE_CUTOFF_MERGES = 5
#: Readers' bases the world's lines were asked about and no sweep answered yet (BR-3.2b).
READER_BASES = 5
#: The health read's lookups of each project's requests and probes (KR-38).
REQUESTS_OF_A_PROJECT: tuple[str, ...] = ("claim-review-queue:spent", "claim-carry:agreement")
#: The count of a project's entries longer than one review reads (KR-49).
OVERSIZED: tuple[str, ...] = ("claim-reviews:oversized",)
#: The requirement coverage report's reads of a project's test files and entries, and the writer's lookup of the
#: holders of a requirement's number (KR-51).
REQUIREMENT_TESTS: tuple[str, ...] = (
    "requirement-coverage:tests", "requirement-coverage:requirements", "requirement-coverage:items",
    "knowledge:requirement-number-holders",
)
#: What writing a branch writes: the node, and the line's journal of observations beside it (ADR-233 BR-D2).
BRANCH_WRITES = (BRANCH_LABEL, LINE_TIP_LABEL)
#: The read of a project's entries for their titles — "Most-read knowledge" and the MCP Live feed (KR-54).
ENTRY_TITLES: tuple[str, ...] = ("knowledge:titles", "knowledge:revision-titles")
#: The two listings of a project's entries to pair (KR-40).
ENTRIES_TO_PAIR: tuple[str, ...] = ("claim-reviews:to-pair", "claim-reviews:to-pair-served")
#: The health read's counts of a window of time (KR-40), each with the index its window is sought by — judged
#: together, on one world.
HEALTH_WINDOW_STATEMENTS: dict[str, tuple[str, str]] = {
    "claim-review-queue:raised-by-reason": (RAISED_BY_REASON_CYPHER, "r:ClaimReviewRequest(raised_at)"),
    "claim-review-queue:carried": (CARRIED_CYPHER, "r:ClaimReviewRequest(obsoleted_at)"),
    "claim-review-queue:raises-closed": (RAISES_CLOSED_CYPHER, "r:ClaimReviewRequest(obsoleted_at)"),
    "claim-review-queue:lines-closed": (LINES_CLOSED_CYPHER, "r:ClaimReviewRequest(obsoleted_at)"),
    "claim-review-queue:checks-measured": (CHECKS_MEASURED_CYPHER, "d:ClaimDelta(applied_at)"),
    "claim-review-queue:health": (HEALTH_ROWS_CYPHER, "r:ClaimReviewRequest(answered_at)"),
    # The open stock of answers, by state (KR-45): its seek finds what stands, not the answers judged long ago. Its
    # window of applications is judged by the gate of history, its projects are read off their review states.
    "claim-review-queue:applications": (APPLICATIONS_CYPHER, "r:ClaimReviewRequest(project_id, application)"),
}
HEALTH_WINDOWS: tuple[str, ...] = tuple(HEALTH_WINDOW_STATEMENTS)
#: The applier's reads of a project's answers open to judgement (KR-45): a pass, the named ones, and the count left.
APPLIER: tuple[str, ...] = (
    "claim-application:verdicts", "claim-application:verdicts-named", "claim-application:open-count",
)
#: The statements KR-22, KR-26, KR-31, KR-34, KR-37, KR-38, KR-40, KR-45, KR-49, KR-51 and KR-54 pinned — each must stay
#: among the pinned.
PINNED: tuple[str, ...] = (
    "claim-reviews:replaced-from", "claim-reviews:raise", "claim-reviews:close-out-of-scope",
    "branches:visible", *LINES_OF_A_PROJECT, "knowledge-review-calibration:code-holds", *REQUESTS_OF_A_PROJECT,
    *ENTRIES_TO_PAIR, *HEALTH_WINDOWS, *APPLIER, *OVERSIZED, *REQUIREMENT_TESTS, *ENTRY_TITLES,
)
#: The label the knowledge writer gives an entry — written through `Neo4jRepository.upsert_node`,
#: which ensures its fqn index before the first node.
ENTRY_LABEL = "KnowledgeEntry"
#: A plan made on stale statistics may cost this much more than a fresh one — a seek on an index whose
#: selectivity is estimated, not a read per row of the world.
STALE_PLAN_COST = 2
#: The spellings a statement is planned in while its index's sample is empty: itself, and every variable its index
#: hints name, all renamed at once, under this many less one other names. Between plans of one cost the planner's pick
#: follows the name (KR-59): of 24 spellings of a statement that ties, 10 to 13 took the worse plan on each of three
#: servers — and the name that decides is the variable the tie stands over, which need not be the first hint's (KR-62).
SPELLINGS = 24
#: Query options of the state that runs the plan made on the empty sample — the cached plan as it stands. Without
#: them a plan older than `cypher.min_replan_interval` (10 s) is made again from the statistics of the moment.
HELD_PLAN = "CYPHER replan=skip "
#: Where the tie of plans on an empty index sample is written down — what a red message sends its reader to.
TIE_ENTRY = "knowledge/note/9bdce8a557d84e7abda3ef48fe905b4c"
#: `requirement-coverage:items` as it stood before KR-59 — the gate's known answer. Beside its seek stands the
#: disjunction the drafts' visibility was spelt with, and on an empty index sample the planner ties between one seek
#: and a union of three: 187 350 rows sought where the window holds 62 450.
ITEMS_THAT_TIED = (
    "\n// requirement-coverage:items\n"
    "MATCH (k:KnowledgeEntry {project_id: $pid})\n"
    "USING INDEX SEEK k:KnowledgeEntry(project_id, content_hash)\n"
    "WHERE k.content_hash IS NOT NULL\n"
    "  AND NOT any(needle IN $requirement_tag WHERE k.tags CONTAINS needle)\n"
    "  AND k.deleted_at IS NULL AND k.archived_at IS NULL AND k.provisional_until IS NULL "
    "AND (k.is_draft IS NULL OR k.is_draft <> 'true' OR k.draft_owner_id = $uid)\n"
    "WITH k, coalesce(k.requirements_named_rule = $rule, false) AS read\n"
    "WHERE NOT read OR k.requirements_named <> '[]'\n"
    "RETURN k.fqn AS fqn, k.title AS title, k.tags AS tags,\n"
    "       CASE WHEN read THEN k.requirements_named END AS named,\n"
    "       CASE WHEN read THEN null ELSE k.content_chars END AS chars\n"
)
#: `claim-review-queue:spent` as it stood before KR-62 — the second known answer. The disjunction over the probe's
#: own properties stands beside its second seek, and on an empty index sample the planner ties between one seek of the
#: probes and a union of two: 13 to 17 of 24 spellings that rename both hinted variables took the union, on each of
#: three servers, and none of 24 that renamed only the first (`TIE_ENTRY`, section 17).
SPENT_THAT_TIED = (
    "\n// claim-review-queue:spent\n"
    "UNWIND $pids AS pid\n"
    "CALL (pid) {\n"
    "  MATCH (r:ClaimReviewRequest)\n"
    "  USING INDEX SEEK r:ClaimReviewRequest(project_id, taken_at)\n"
    "  WHERE r.project_id = pid AND r.taken_at >= $day AND r.requested_at IS NULL\n"
    "  RETURN count(r) AS requests, count(CASE WHEN r.task = 'pair' THEN 1 END) AS pairs\n"
    "}\n"
    "CALL (pid) {\n"
    "  MATCH (p:ClaimReviewProbe)\n"
    "  USING INDEX SEEK p:ClaimReviewProbe(project_id, taken_at)\n"
    "  WHERE p.project_id = pid AND p.taken_at >= $day\n"
    "    AND (p.requested_at IS NULL OR p.requested_at >= p.taken_at)\n"
    "  RETURN count(p) AS probes\n"
    "}\n"
    "RETURN pid AS project_id, requests + probes AS spent, probes AS probes_today,\n"
    "       requests - pairs AS code_today, pairs AS pairs_today\n"
)
#: An operator that unites the rows of several plans, by the part of its name every such operator carries (`Union`,
#: `OrderedUnion`, …). A statement that wants one says `UNION` in its text; one the planner made of a disjunction
#: beside a seek is a second plan of one cost on an empty index sample, and reads the seek's rows once per branch
#: (KR-62, `TIE_ENTRY`).
UNION_OPERATOR = "Union"
ASKS_FOR_A_UNION = re.compile(r"\bUNION\b", re.IGNORECASE)
#: Of the raised requests, every this-many has an older state of the same subject standing, so the
#: search for it answers something.
STANDING_EVERY = 10
#: The stand when the close-out's dismissal walked from the line (2026-10-29, KR-25 step 0): 7 176 502
#: nodes for 10 619 positions, 49 of them replaced. The close-out's world keeps those proportions: the
#: code of another project beside it, and a replaced position every `REPLACED_EVERY`-th.
NODES_PER_POSITION = 7_176_502 / 10_619
REPLACED_EVERY = 10_619 // 49
#: The project whose code the store holds beside the world's — an installation's other projects.
OTHER_PID = "cccccccc-1111-2222-3333-444444444444"
#: Nodes written or deleted per statement when the store is filled or wiped — the close-out's world
#: holds an installation's worth, which one transaction should not carry.
STORE_PAGE = 100_000
#: An expansion that reads every position of the request's line — the close-out's dismissal walking
#: from the line to find a replacement it could have found from the position (KR-25).
FROM_THE_LINE = r"^Expand\(All\)(@\w+)? \(b\)<-\[\w+:CLAIMED_ON\]-"
#: A read of every node of a label, whatever project each belongs to — what a lookup by project and name
#: must not cost once an index serves it (KR-26).
LABEL_SCAN = r"^NodeByLabelScan"
#: A read of every node an index holds, whatever project each belongs to — the holders of a requirement's number were
#: looked for by scanning the fqn index of every entry of the installation (KR-51).
INDEX_SCAN = r"^NodeIndexScan"
#: A read of every review request of the installation. The stock of answers reads every project's review state — one
#: a project, the list of projects it answers for (KR-45) — and that scan is not this one.
REQUEST_SCAN = r"^NodeByLabelScan(@\w+)? \w+:ClaimReviewRequest\b"
#: What a window of the health read must not hold, where it is not every scan of a label.
HEALTH_FORBIDS: dict[str, tuple[str, ...]] = {"claim-review-queue:applications": (REQUEST_SCAN,)}
#: A cache of the close-out's request's properties, read once by its head and read by nothing past it —
#: an operator that only adds store accesses, placed or not as the planner's estimates fall (KR-26).
REQUEST_CACHED = r"^CacheProperties(@\w+)? .*\br\.\w+"
#: The other project's repository, and how many lines it holds beside the world's under the same names.
OTHER_REPO = "dddddddd-1111-2222-3333-444444444444"
OTHER_PROJECT_LINES = 300
#: Entries of the other project never compared with their neighbours, one on each of its first lines — what a
#: listing of its entries to pair answers; a pass that served lines there served the first few of them.
TO_PAIR_ENTRIES = 20
TO_PAIR_SERVED_LINES = 7
#: A moment every entry of the world was written before, as the listing compares it: by then each is quiet.
QUIET_BY = "2999-01-01T00:00:00+00:00"
#: Two more repositories of the world's project: each with a base under a name of its own and a line, so a
#: line that read another repository's base answers wrongly (KR-31).
SIBLING_REPOS = (
    ("eeeeeeee-1111-2222-3333-444444444444", "develop"),
    ("ffffffff-1111-2222-3333-444444444444", "trunk"),
)
SIBLING_LINE = "side"
#: Every line of the world's project: the lines world and its base, and each sibling's base and line.
PROJECT_LINES = LINES + 1 + 2 * len(SIBLING_REPOS)
#: Lines with an overlay, and entries anchored on them waiting for a commit; of those, how many were anchored
#: under an earlier incarnation of their line — what the two reads of anchors have to find.
LINES_WITH_AN_OVERLAY = 7
PENDING_ANCHORS = 20
STALE_INCARNATION_ANCHORS = 6
#: Positions whose check holds code never compared, on the project's lines and as many on the other project's
#: lines of the same names — what the completion's listing must count, and a listing that lost its project
#: would count twice (KR-38).
UNCOMPARED_POSITIONS = 20
#: What a line of the project costs a read of every line (KR-31, form of 2026-11-03). Each property it reads, at
#: most twice: once cached, and once more where the store holds no token for that key yet — this test's store
#: never saw `overlay_recipe`, the stand does (KR-24), which is 7 accesses a line here against under 1 there.
PER_PROPERTY = 2
#: Beyond the properties: the seek of the line, and the seek of the base with its filter (3); each walk out of a
#: line, found or not, at most (3); and the repository of every base, read per line, and of the line itself.
PER_LINE_SEEKS = 3
PER_WALK = 3
PER_REPOSITORY = 1 + len(SIBLING_REPOS) + 1
#: A read of the project's lines takes seconds at this volume (2026-11-03); one still running after this is the
#: quadratic read a plan with no scan in it can be, and waiting out its minutes says nothing more.
READ_BOUND_S = 120
#: The projects one health read asks about at once (KR-38): the world's, ten times the largest project's
#: requests and probes; another, today's largest; and one holding none — whose row a read must still answer.
QUIET_PID = "99999999-1111-2222-3333-444444444444"
HELD_BY: dict[str, tuple[int, int]] = {
    PID: (HEADROOM * REVIEW_REQUESTS_LARGEST, HEADROOM * REVIEW_PROBES_LARGEST),
    OTHER_PID: (REVIEW_REQUESTS_LARGEST, REVIEW_PROBES_LARGEST),
    QUIET_PID: (0, 0),
}
#: Every status a request is written in — the lookups count requests of any status.
REQUEST_STATUSES = (
    REQUEST_PENDING, REQUEST_LEASED, REQUEST_ANSWERED, REQUEST_OBSOLETE, REQUEST_COULD_NOT_REVIEW, REQUEST_FAILED,
)
#: The day the spending is read for, and the moments its world holds: taken that day or the day before, asked
#: for by a person before the take or after it.
DAY = "2026-11-10T00:00:00+00:00"
TAKEN_TODAY = "2026-11-10T08:00:00+00:00"
TAKEN_THE_DAY_BEFORE = "2026-11-09T08:00:00+00:00"
ASKED_BEFORE_THE_TAKE = "2026-11-10T07:00:00+00:00"
ASKED_AFTER_THE_TAKE = "2026-11-10T09:00:00+00:00"
#: When the world's first holdout was answered; each next one a second later, so the newest are known.
ANSWERED_FROM = datetime(2026, 11, 1, tzinfo=UTC)
#: Rows written per statement when the requests and probes are laid down.
HEALTH_PAGE = 20_000


def pinned_statements() -> dict[str, str]:
    """Every tagged statement of those modules that pins an index seek, by its tag."""
    return {
        statement_name(value): value
        for module, tag in TAGGED
        for value in vars(module).values()
        if isinstance(value, str) and tag in value and "USING INDEX SEEK" in value
    }


@pytest_asyncio.fixture
async def store(neo4j_container: Neo4jContainer) -> AsyncGenerator[tuple[Neo4jRepository, AsyncDriver], None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await _wipe(repo)
        try:
            yield repo, driver
        finally:
            await _wipe(repo)
            await repo.close()


@dataclass(frozen=True)
class Ran:
    """What one statement cost and answered, summed over its batches."""

    #: The plan of every batch, one line per operator.
    plans: tuple[tuple[str, ...], ...]
    db_hits: int
    answer: tuple[tuple[tuple[str, Any], ...], ...]
    #: Store accesses by operator, summed over the batches — what a red message names.
    by_operator: Counter[str]
    #: The plan of the statement drawn where PROFILE draws its subqueries (`Subject.drawn`), if any —
    #: with the accesses of each operator.
    drawn: Counter[str] = field(default_factory=Counter)
    #: What the planner said about tokens the store has never held: each costs an access per row (KR-24).
    unknown_tokens: frozenset[str] = frozenset()
    #: Rows by operator, summed over the batches — what a seek found, against what its window holds (KR-40).
    rows_by_operator: Counter[str] = field(default_factory=Counter)

    def seeks(self, index: str) -> bool:
        """Every batch's plan seeks ``index``."""
        return all(any(op.startswith("NodeIndexSeek") and index in op for op in plan) for plan in self.plans)

    def rows_sought(self, index: str) -> int:
        """The rows the seeks of ``index`` found, over every batch."""
        return sum(
            rows for op, rows in self.rows_by_operator.items() if op.startswith("NodeIndexSeek") and index in op
        )

    def holding(self, patterns: tuple[str, ...]) -> list[str]:
        """The operators matching any of ``patterns``, with their accesses — of the statement's own
        plan and of its drawn plan, where it has one: each draws what the other cannot."""
        plan = {**self.by_operator, **self.drawn}
        return [f"{op} {hits}" for op, hits in plan.items() if any(re.match(p, op) for p in patterns)]

    def heaviest(self) -> str:
        return "; ".join(f"{op} {hits}" for op, hits in self.by_operator.most_common(3))


#: The close-out's plan as it ran on 2026-11-02, second run of the bundle, the carry world of KR-12 — its
#: form `73435676`, recovered from the operator list's digest and checked against a stored plan. A
#: `CacheProperties` over the requests' properties that neither seek below it uses: two more store
#: accesses per request, 88 201 against 83 161 — one run in three, on one code and one store.
PLAN_THAT_CACHED_THE_REQUEST = (
    "ProduceResults@neo4j closed",
    "EagerAggregation@neo4j count(r) AS closed",
    "SetProperties@neo4j r.status = $obsolete, r.cause = cause, r.obsoleted_at = $now",
    "Filter@neo4j cause IS NOT NULL",
    "Projection@neo4j CASE WHEN k IS NOT NULL",
    "Apply@neo4j ",
    "NodeIndexSeek@neo4j RANGE INDEX r:ClaimReviewRequest(project_id, status) "
    "WHERE project_id = $pid AND status = $pending",
    "CacheProperties@neo4j r.line_fqn, r.entry_fqn",
    "Optional@neo4j r",
    "NodeIndexSeek@neo4j RANGE INDEX other:KnowledgeEntry(fqn) WHERE fqn = r.other_entry_fqn",
    "Optional@neo4j r, other",
    "NodeIndexSeek@neo4j RANGE INDEX b:Branch(fqn) WHERE fqn = r.line_fqn",
    "Optional@neo4j r, other, b",
    "NodeIndexSeek@neo4j RANGE INDEX k:KnowledgeEntry(fqn) WHERE fqn = r.entry_fqn",
)


def _by_operator(plan: Mapping[str, Any], key: str) -> Counter[str]:
    """Every operator of a profiled plan with its own ``key`` — `dbHits` or `rows` — keyed as `plan_operators`
    names it."""
    counted = Counter({plan_operators({**plan, "children": ()})[0]: int(plan.get(key, 0))})
    for child in plan.get("children", ()):
        counted.update(_by_operator(child, key))
    return counted


def _hits_by_operator(plan: Mapping[str, Any]) -> Counter[str]:
    return _by_operator(plan, "dbHits")


async def _ran(
    driver: AsyncDriver, statement: str, batches: list[dict[str, Any]], *, timeout: float | None = None,
    options: str = "",
) -> Ran:
    """``statement`` profiled once per batch inside ONE write transaction, as the sweep issues it,
    then rolled back — so every state meets the same world. ``options`` are query options said before it
    (`HELD_PLAN`)."""
    plans: list[tuple[str, ...]] = []
    hits = 0
    by_operator: Counter[str] = Counter()
    rows: Counter[str] = Counter()
    answer: list[tuple[tuple[str, Any], ...]] = []
    unknown: frozenset[str] = frozenset()
    async with driver.session(database="neo4j") as session:
        tx = await session.begin_transaction(timeout=timeout)
        try:
            for params in batches:
                profiled = cast("LiteralString", f"{options}PROFILE {statement}")
                result = await tx.run(profiled, with_reading_posture(params))
                answer.extend(tuple(sorted(row.items())) for row in await result.data())
                summary = await result.consume()
                profile = summary.profile
                assert profile, "PROFILE returned no plan"
                unknown |= unrecognized_tokens(summary)
                plans.append(tuple(plan_operators(profile)))
                hits += db_hits(profile)
                by_operator.update(_hits_by_operator(profile))
                rows.update(_by_operator(profile, "rows"))
        finally:
            await tx.rollback()
    # By `repr`: an answer may hold null beside a string in one column (the health's rows do), which do not compare.
    return Ran(
        tuple(plans), hits, tuple(sorted(answer, key=repr)), by_operator, unknown_tokens=unknown, rows_by_operator=rows,
    )


@dataclass(frozen=True)
class Subject:
    """How a pinned statement runs at ten times the volume: its world, the batches the sweep would
    send, the index it must seek, and a small batch to plan it on before the world exists."""

    statement: str
    index: str
    build: Callable[[Neo4jRepository], Awaitable[list[dict[str, Any]]]]
    on_empty: list[dict[str, Any]]
    #: Labels its world writes beyond the claim and the request — each gets the fqn index the product's
    #: write path gives it before anything is planned, or the gate measures a schema the product never
    #: runs, and the index the world then creates drops the plan made on the empty store.
    labels: tuple[str, ...] = ()
    #: Operators the plan must not hold, as patterns over its operator lines (KR-25) — read off the
    #: statement's own plan and the drawn one.
    forbids: tuple[str, ...] = ()
    #: The statement as PROFILE draws it: a subquery inside a CASE is a nested plan whose operators
    #: PROFILE does not show, so what a subject forbids there is read off this one as well.
    drawn: Callable[[], str] | None = None
    #: The rows it must answer on its world, where the number is known beforehand — a plan judged on a
    #: statement that finds nothing says little.
    rows: int | None = None
    #: The store accesses it may cost at most, from its form: a seek per line of the project per line is a
    #: plan with no scan in it, and is the quadratic read this gate exists to stop.
    ceiling: int | None = None
    #: The rows its seek of `index` must find, known from the world — the rows of the statement's window, not of
    #: the history beside it (KR-40): a seek over a range holding the history passes the hint and the scan's ban.
    head_rows: int | None = None


#: The positions of the checks world a live position replaces (`_replaced_positions`) — what `claim-reviews:
#: replaced-from` must answer on it. Without them the statement found nothing and its plan was judged on no work
#: (KR-62).
REPLACED_POSITIONS = len(range(REPLACED_EVERY // 2, POSITIONS, REPLACED_EVERY))


async def _replaced_from_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The checks world of KR-14 with every ``REPLACED_EVERY``-th position replaced on its line by the review's own
    writer — every position of the line asked about, as one pass asks."""
    await _pending_world(repo, pending=False)
    assert await _replaced_positions(repo) == REPLACED_POSITIONS
    rows = await repo.query("MATCH (c:KnowledgeClaim) RETURN c.fqn AS fqn")
    assert len(rows) == POSITIONS + REPLACED_POSITIONS
    return [{"claim_fqns": sorted(str(row["fqn"]) for row in rows)}]


def _spec(i: int, signature: str) -> RequestSpec:
    return RequestSpec(
        entry_fqn=f"{PID}::knowledge/note/{i}", line_fqn=branch_fqn(PID, REPO, "main"), incarnation="1",
        entry_hash="h1", code_signature=signature, reasons=(REASON_CODE_CHANGED,), not_before="",
    )


def _raise_batches(specs: list[RequestSpec], stamp: str) -> list[dict[str, Any]]:
    """The batches `claim_reviews._raise` sends for ``specs``."""
    return [
        {
            "rows": [
                {"fqn": request_fqn(PID, spec), "props": _request_props(PID, spec, stamp)}
                for spec in specs[start:start + RAISE_STATEMENT_ROWS]
            ],
            "pid": PID, "now": stamp, "pending": REQUEST_PENDING, "obsolete": REQUEST_OBSOLETE,
            "code": KNOWLEDGE_REVIEW_TASK_CODE, "pair": KNOWLEDGE_REVIEW_TASK_PAIR,
        }
        for start in range(0, len(specs), RAISE_STATEMENT_ROWS)
    ]


async def _raise_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The carry world of KR-12, where one pass raises a request for every position — and an older
    state of every ``STANDING_EVERY``-th standing, written as a raise writes one, for the raise to set
    aside."""
    await _wipe(repo)
    await _carry_world(repo, PID, moved_read=True)
    stamp = datetime.now(UTC).isoformat()
    standing = [_spec(i, f"old-{i}") for i in range(0, POSITIONS, STANDING_EVERY)]
    await repo.query(
        "UNWIND $rows AS row CREATE (r:ClaimReviewRequest:Entity:BaseEntity) "
        "SET r = row.props, r.fqn = row.fqn, r.status = $pending, r.raised_at = $now",
        rows=[{"fqn": request_fqn(PID, spec), "props": _request_props(PID, spec, stamp)} for spec in standing],
        pending=REQUEST_PENDING, now=stamp,
    )
    return _raise_batches([_spec(i, f"s{i}") for i in range(POSITIONS)], stamp)


async def _wipe(repo: Neo4jRepository) -> None:
    """Every node gone, a page per statement."""
    page = "MATCH (n) WITH n LIMIT $page DETACH DELETE n RETURN count(*) AS n"
    while (await repo.query(page, page=STORE_PAGE))[0]["n"]:
        pass


async def _other_projects_code(repo: Neo4jRepository, count: int) -> None:
    """``count`` code nodes of another project — what an installation's store mostly holds. Written
    after the world, so the world's own writes never look among them."""
    for start in range(0, count, STORE_PAGE):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "CREATE (f:Function:Entity {fqn: $pid + '::python_function/m.f' + toString(i), project_id: $pid})",
            start=start, end=min(count, start + STORE_PAGE), pid=OTHER_PID,
        )


async def _replaced_positions(repo: Neo4jRepository) -> int:
    """A live position on the line replacing every ``REPLACED_EVERY``-th position of the carry world,
    written by the review's own writer — the close-out closes their requests as set aside."""
    line = branch_fqn(PID, REPO, "main")
    replaced = list(range(REPLACED_EVERY // 2, POSITIONS, REPLACED_EVERY))
    entries = [f"{PID}::knowledge/note/replacing-{i}" for i in replaced]
    await repo.query(
        "UNWIND $fqns AS fqn MERGE (k:KnowledgeEntry {fqn: fqn}) "
        "SET k:Entity, k.project_id = $pid, k.content_hash = 'h1'",
        fqns=entries, pid=PID,
    )
    outcome = await apply_claim_delta(repo, line=ReviewLine(PID, REPO, "main"), ops=[
        ClaimOp(
            op="add", entry_fqn=entry, entry_hash_read="h1",
            content=ClaimContent(kind="", check=CodeCheck(commit="c2")),
            supersedes=(Supersession(claim_fqn_for(PID, f"{PID}::knowledge/note/{i}", line, "1"), since_commit="c2"),),
        )
        for i, entry in zip(replaced, entries, strict=True)
    ])
    assert (len(outcome.applied), outcome.refused) == (len(replaced), [])
    return len(replaced)


async def _close_out_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The carry world of KR-12 with the request one pass raises for every position standing — the
    world the close-out ran over when its plan was seen to float. Every ``STANDING_EVERY``-th was raised
    for a retired reason only, and every ``REPLACED_EVERY``-th position is replaced on its line, so the
    close-out has something to close for either cause and both plans must agree on it. Beside it, the
    code of another project in the stand's proportion (KR-25)."""
    await _wipe(repo)
    await _carry_world(repo, PID, moved_read=True)
    replacing = await _replaced_positions(repo)
    stamp = datetime.now(UTC).isoformat()
    specs = [
        replace(_spec(i, f"s{i}"), reasons=(REASON_NEVER_CHECKED,)) if i % STANDING_EVERY == 0 else _spec(i, f"s{i}")
        for i in range(POSITIONS)
    ]
    await repo.query(
        "UNWIND $rows AS row CREATE (r:ClaimReviewRequest:Entity:BaseEntity) "
        "SET r = row.props, r.fqn = row.fqn, r.status = $pending, r.raised_at = $now",
        rows=[{"fqn": request_fqn(PID, spec), "props": _request_props(PID, spec, stamp)} for spec in specs],
        pending=REQUEST_PENDING, now=stamp,
    )
    await _other_projects_code(repo, round(NODES_PER_POSITION * (POSITIONS + replacing)))
    return [_close_out_of_scope_params(PID, stamp)]


def _close_out_dismissal() -> str:
    """The close-out's dismissal drawn: the statement's own expression as a WHERE after its own head."""
    found = re.search(r"WHEN (k IS NOT NULL AND b IS NOT NULL AND \(.*?\)) THEN \$cause_dismissed",
                      CLOSE_OUT_OF_SCOPE_CYPHER, re.DOTALL)
    assert found, "the close-out no longer closes a request as set aside on its line"
    expression = found.group(1)
    assert dismissed_on_line("k", "b") in expression and dismissed_on_line("other", "b") in expression, (
        "the close-out no longer asks `dismissed_on_line` of the entry and of the pair's other entry"
    )
    head = CLOSE_OUT_OF_SCOPE_CYPHER[: CLOSE_OUT_OF_SCOPE_CYPHER.index("WITH r, CASE")]
    return f"{head}WITH r, k, b, other WHERE {expression} RETURN count(r) AS dismissed"


def _reader_on(name: str) -> dict[str, Any]:
    """What `visible_branches_by_distance` asks for a reader on ``name`` who named no repository."""
    return {"project_id": PID, "name": name, "repo_id": "", "deleted": BRANCH_STATUS_DELETED}


async def _visible_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The lines world of KR-16 and, beside it, another project's lines under the same names — what a
    scan of the label reads and a seek of the project's own branches does not."""
    await _lines_world(repo)
    stats = await sync_branches(repo, project_id=OTHER_PID, repo_id=OTHER_REPO, branches=[
        BranchSpec(name="main", tip_sha="c1", is_default=True, is_base=True, parent_inferred=False),
        *(BranchSpec(name=_feature(i), tip_sha=f"o{i}", parent="main") for i in range(OTHER_PROJECT_LINES)),
    ], merges=[])
    assert not stats.refused, stats.refused
    reader = _reader_on(_feature(0))
    rows = await repo.query(VISIBLE_BRANCHES, **reader)
    assert {str(row["name"]) for row in rows} == {"main", _feature(0)}, (
        f"the reader on {_feature(0)} no longer sees its line and its base, so the plan judged here answers "
        f"nothing: {rows}"
    )
    return [reader]


async def _sibling_repositories(repo: Neo4jRepository) -> None:
    """Two more repositories of the project, each with its base under another name and a line."""
    for repo_id, base in SIBLING_REPOS:
        stats = await sync_branches(repo, project_id=PID, repo_id=repo_id, branches=[
            BranchSpec(name=base, tip_sha=f"{base}-tip", is_default=True, is_base=True, parent_inferred=False),
            BranchSpec(name=SIBLING_LINE, tip_sha=f"{base}-line", parent=base),
        ], merges=[])
        assert not stats.refused, stats.refused


async def _pending_anchors(repo: Neo4jRepository) -> None:
    """Entries anchored on the project's lines by the write path's own writer, waiting for a commit, some
    of them under an earlier incarnation of their line."""
    entries = [f"{PID}::knowledge/note/anchored-{i}" for i in range(PENDING_ANCHORS)]
    async with repo.write_transaction(ENTRY_LABEL) as tx:
        await tx.query(
            "UNWIND $fqns AS fqn CREATE (k:KnowledgeEntry:Entity {fqn: fqn, project_id: $pid})",
            fqns=entries, pid=PID,
        )
    for i, entry in enumerate(entries):
        anchored = await anchor_entry(
            repo, project_id=PID, entry_fqn=entry, anchors=[BranchAnchor(repo_id=REPO, branch=_feature(i))],
        )
        assert anchored.written == 1, anchored
    await repo.query(
        "UNWIND $fqns AS fqn MATCH (:KnowledgeEntry {fqn: fqn})-[a:ANCHORED_IN]->() SET a.incarnation = '0'",
        fqns=entries[:STALE_INCARNATION_ANCHORS],
    )


async def _uncompared_positions(repo: Neo4jRepository) -> None:
    """`UNCOMPARED_POSITIONS` entries of the project and as many of the other project, each holding a position on
    a line of its own project whose check names code never compared, in the shape the measure leaves it."""
    fingerprints = json.dumps({"python_function/m.f0": ""})
    assert UNKNOWN_IN_JSON in fingerprints, "the world's positions no longer name code never compared"
    for project, repo_id in ((PID, REPO), (OTHER_PID, OTHER_REPO)):
        await repo.query(
            "UNWIND range(0, $n - 1) AS i "
            "MATCH (b:Branch {fqn: $lines[i]}) "
            "CREATE (k:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/uncompared-' + toString(i), "
            "    project_id: $pid, content_hash: 'h1'}) "
            "CREATE (k)-[:HAS_CLAIM]->(c:KnowledgeClaim:Entity {fqn: k.fqn + '@' + b.fqn, project_id: $pid, "
            "    entry_hash: 'h1', archived_at: '', verified_commit: 'c1', updated_at: toString(i), "
            "    verified_fingerprints: $fingerprints})-[:CLAIMED_ON {incarnation: '1'}]->(b)",
            n=UNCOMPARED_POSITIONS, pid=project, fingerprints=fingerprints,
            lines=[branch_fqn(project, repo_id, _feature(i)) for i in range(UNCOMPARED_POSITIONS)],
        )


async def _lines_of_a_project_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The world of `branches:visible` — the lines of KR-16 and another project's under the same names —
    with the rest of what a read of a project's lines answers from. Its statements take their parameters
    as they stand (`Subject.on_empty`): this world's project and repository are constants."""
    await _visible_world(repo)
    await _sibling_repositories(repo)
    await _pending_anchors(repo)
    await _uncompared_positions(repo)
    await _merges_no_journal_places(repo)
    await _bases_readers_asked(repo)
    names = [_feature(i) for i in range(LINES_WITH_AN_OVERLAY)]
    await repo.query(
        "MATCH (b:Branch) WHERE b.project_id IN $projects AND b.name IN $names SET b.overlay_sha = 'o1'",
        projects=[PID, OTHER_PID], names=names,
    )
    return []


async def _merges_no_journal_places(repo: Neo4jRepository) -> None:
    """`LINE_CUTOFF_MERGES` of the world's lines merged into the base and placed on no journal yet — what the
    merges' listing looks for (BR-3.2)."""
    await repo.query(
        "UNWIND $sources AS source "
        "MATCH (s:Branch {fqn: source}), (t:Branch {fqn: $target}) MERGE (s)-[:MERGED_INTO]->(t)",
        sources=[branch_fqn(PID, REPO, _feature(i)) for i in range(LINE_CUTOFF_MERGES)],
        target=branch_fqn(PID, REPO, "main"),
    )


async def _bases_readers_asked(repo: Neo4jRepository) -> None:
    """`READER_BASES` bases readers sent on the world's lines, in the shape `reader_bases.ASK_CYPHER` leaves them
    — what the bases' listing looks for (BR-3.2b)."""
    await repo.query(
        "UNWIND range(0, $n - 1) AS i "
        "MATCH (b:Branch {fqn: $lines[i]}) "
        "CREATE (b)-[:ASKED_BASE]->(:LineBase:Entity {fqn: b.fqn + '#base@' + toString(i), project_id: $pid, "
        "    branch_fqn: b.fqn, sha: 'base-' + toString(i), asked_at: datetime()})",
        n=READER_BASES, pid=PID, lines=[branch_fqn(PID, REPO, _feature(i)) for i in range(READER_BASES)],
    )


async def _their_positions(repo: Neo4jRepository) -> list[str]:
    """As many entries of another project as the base holds, each with a position of code on one of that
    project's lines in the very shape the base's own carry — every one a candidate of the code task's pool but
    for its project. What a read that starts from anything but the project's entries reads, and a seek of the
    project's entries does not (KR-34). Returns their fqns."""
    lines = [branch_fqn(OTHER_PID, OTHER_REPO, _feature(i)) for i in range(OTHER_PROJECT_LINES)]
    for start in range(0, BASE_ENTRIES, STORE_PAGE // 20):
        await repo.query(
            "UNWIND range($start, $end - 1) AS i "
            "MATCH (b:Branch {fqn: $lines[i % size($lines)]}) "
            "CREATE (k:KnowledgeEntry:Entity {fqn: $pid + '::knowledge/note/theirs-' + toString(i), project_id: $pid, "
            "    type: 'note', content_hash: 'theirs-' + toString(i), uncommitted_state: 'read', "
            "    written_against: '{\"repo/m0.py\": \"fp-file-0\"}'}) "
            "CREATE (k)-[:HAS_CLAIM]->(c:KnowledgeClaim:Entity {fqn: k.fqn + '@line', project_id: $pid, "
            "    entry_hash: k.content_hash, archived_at: '', verified_commit: 'c1', "
            "    verified_fingerprints: '{\"python_function/m.f0\": \"fp-0\"}'})-[:CLAIMED_ON {incarnation: '1'}]->(b)",
            start=start, end=min(start + STORE_PAGE // 20, BASE_ENTRIES), lines=lines, pid=OTHER_PID,
        )
    return [f"{OTHER_PID}::knowledge/note/theirs-{i}" for i in range(BASE_ENTRIES)]


async def _code_holds_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The calibration's ten-times base by its own builders — `BASE_ENTRIES` entries, a position of code on
    the base's line for all but the declarations' — beside the installation's other projects: the lines of
    KR-16 and another project's (`_visible_world`), and that project's entries holding the same positions on
    its own lines (KR-34). The pool read answers the base's entries only: asked to read the other project's
    first, a read that lost the project would answer with them."""
    await _visible_world(repo)
    await _entries(repo)
    await _code(repo)
    theirs = await _their_positions(repo)
    assert BASE_ENTRIES - 2 * BASE_DECLARED > CODE_HOLDS_SCAN, "the base no longer fills the pool's bound"
    rows = await repo.query(
        CODE_HOLDS_CYPHER, **code_holds_params(BASE_PID, exclude=[], prefer=theirs[:CODE_HOLDS_SCAN]),
    )
    strangers = [row["entry"] for row in rows if not str(row["entry"]).startswith(f"{BASE_PID}::")]
    assert (len(rows), strangers[:3]) == (CODE_HOLDS_SCAN, []), (
        f"the pool read answered {len(rows)} rows, {len(strangers)} of another project's entries: {strangers[:3]}"
    )
    return [code_holds_params(BASE_PID, exclude=[], prefer=[])]


#: The count's world (KR-49): ten times the largest project's entries too long for one review, beside ten times as
#: many short ones of the same project and as many long ones of another — a seek that lost the length or the
#: project reads those.
OVERSIZED_LONG = HEADROOM * OVERSIZED_ENTRIES_LARGEST
OVERSIZED_SHORT = 10 * OVERSIZED_LONG


async def _requirement_tests_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The coverage report's files of a project at ten times the profile, by that test's own builders, beside as many
    of another project — what a read that lost the project, or scanned the label, reads too (KR-51)."""
    await ten_times_the_largest_files(repo, PID, requirements=HEADROOM * REQUIREMENTS_LARGEST)
    await files_holding_no_mark(repo, OTHER_PID, TEN_TIMES_FILES)
    return [_requirement_tests_asked()]


def _requirement_tests_asked() -> dict[str, Any]:
    return {"pid": PID, "marked": sorted(MARKED_EXTENSIONS)}


#: The coverage report's entries at ten times the profile (KR-51): every entry the project stores, a body of a
#: character each (the plan reads none), the spec among them; beside as many of another project's.
COVERAGE_ENTRIES = HEADROOM * KNOWLEDGE_ENTRIES_STORED_LARGEST
COVERAGE_REQUIREMENTS = HEADROOM * REQUIREMENTS_LARGEST
COVERAGE_ITEMS = HEADROOM * REQUIREMENT_ITEMS_LARGEST
COVERAGE_SOUGHT = COVERAGE_ENTRIES + COVERAGE_REQUIREMENTS + COVERAGE_ITEMS
#: A number the holders' lookup asks for, and how many of the world's requirements start with it: itself and
#: R-KR-450…459 — the lookup narrows by the start, the writer judges the number whole.
HELD_NUMBER = "R-KR-45"
HELD_NUMBER_STARTS = 11


async def _requirement_entries_world(repo: Neo4jRepository) -> None:
    await ten_times_the_largest_base(repo, PID, body="x", count=COVERAGE_ENTRIES)
    await ten_times_the_largest_spec(repo, PID, requirements=COVERAGE_REQUIREMENTS, items=COVERAGE_ITEMS)
    await ten_times_the_largest_base(repo, OTHER_PID, body="y", count=COVERAGE_SOUGHT)


def _requirements_asked() -> dict[str, Any]:
    return {"pid": PID, "requirement_tag": knowledge_rows.tag_needles(["requirement"]), "uid": ""}


def _items_asked() -> dict[str, Any]:
    return {**_requirements_asked(), "rule": REQUIREMENTS_NAMED_RULE}


def _holders_asked() -> dict[str, Any]:
    return {
        "pid": PID, "fqn": "", "number": HELD_NUMBER,
        "requirement_tag": knowledge_rows.tag_needles(["requirement"]),
    }


def _titles_asked() -> dict[str, Any]:
    # The choice of each entry's text names the scope's parameters (BR-4.4c): a reader no branch scope narrows.
    return {**ReadScope().params(), "pid": PID, "uid": ""}


def _titles_statement() -> str:
    """The narrow read as it runs for a reader of titles whose project no branch scope narrows."""
    filters = knowledge_listing._listing_filters(knowledge_listing.ListingAsk(project_id=PID), ReadScope())  # noqa: SLF001
    return knowledge_listing._build_knowledge_titles_cypher(**filters)  # noqa: SLF001


def _revision_titles_statement() -> str:
    """The narrow read of revisions as the hourly vector reconcile runs it (BR-4.5b-3b): every branch, no narrowing."""
    filters = knowledge_listing._listing_filters(knowledge_listing.ListingAsk(project_id=PID), ReadScope())  # noqa: SLF001
    return knowledge_listing._build_revision_titles_cypher(**filters)  # noqa: SLF001


def _coverage_world(
    asked: Callable[[], dict[str, Any]],
) -> Callable[[Neo4jRepository], Awaitable[list[dict[str, Any]]]]:
    async def build(repo: Neo4jRepository) -> list[dict[str, Any]]:
        await _requirement_entries_world(repo)
        return [asked()]
    return build


async def _oversized_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    rows = [
        {"fqn": f"{pid}::knowledge/note/{kind}-{i}", "pid": pid, "chars": chars}
        for pid, kind, chars, count in (
            (PID, "long", ENTRY_MAX_CHARS + 1, OVERSIZED_LONG), (PID, "short", ENTRY_MAX_CHARS, OVERSIZED_SHORT),
            (OTHER_PID, "long", ENTRY_MAX_CHARS * 2, OVERSIZED_LONG),
        )
        for i in range(count)
    ]
    async with repo.write_transaction(ENTRY_LABEL, "KnowledgeReviewState") as tx:
        await tx.query(
            "UNWIND $rows AS row CREATE (k:KnowledgeEntry:Entity {fqn: row.fqn}) "
            "SET k.project_id = row.pid, k.content_chars = row.chars, k.content_hash = row.fqn, k.type = 'note'",
            rows=rows,
        )
        await tx.query(
            "CREATE (s:KnowledgeReviewState:Entity {fqn: $fqn}) SET s.project_id = $pid",
            fqn=_oversized_params(PID, "2026-11-16T00:00:00+00:00")["fqn"], pid=PID,
        )
    return [_oversized_params(PID, "2026-11-16T00:00:00+00:00")]


def _request_row(pid: str, i: int) -> dict[str, Any]:
    """The ``i``-th request of ``pid``: every status, both tasks and the task-less form, taken today, the day
    before or never, some asked for by a person, every fiftieth held out of the carry — a property left `None` is
    not written. As the writers leave it (KR-40): only an answered request has `answered_at`, and only an answered
    holdout the model's agreement, both from the one statement that records the answer; every answer its
    `application` (KR-45) — "" not judged yet, else what the applier judged and when."""
    held_out = i % 50 == 0
    answered = REQUEST_STATUSES[i % len(REQUEST_STATUSES)] == REQUEST_ANSWERED
    application = _application_of(i) if answered else None
    return {
        "application": application,
        "application_at": (ANSWERED_FROM + timedelta(seconds=i, minutes=1)).isoformat() if application else None,
        "fqn": f"{pid}::claim-review/{i}", "project_id": pid, "status": REQUEST_STATUSES[i % len(REQUEST_STATUSES)],
        "task": {0: KNOWLEDGE_REVIEW_TASK_PAIR, 1: None}.get(i % 4, KNOWLEDGE_REVIEW_TASK_CODE),
        "taken_at": {0: TAKEN_TODAY, 3: TAKEN_THE_DAY_BEFORE}.get(i % 6),
        "requested_at": ASKED_BEFORE_THE_TAKE if i % 7 == 0 else None,
        "carry": CARRY_HOLDOUT if held_out else None,
        "carry_agreed": ("true" if i % 300 == 50 else "false") if held_out and answered else None,
        "answered_at": (ANSWERED_FROM + timedelta(seconds=i)).isoformat() if answered else None,
    }


#: What became of the answers, in turn: open — not judged yet, held in both spellings — and settled.
APPLICATIONS_IN_TURN = (
    "", APPLICATION_HELD, "proposed", APPLICATION_MISMATCHED, APPLICATION_APPLIED, APPLICATION_REFUSED,
    APPLICATION_SUPERSEDED, APPLICATION_APPLIED,
)


def _application_of(i: int) -> str:
    return APPLICATIONS_IN_TURN[(i // len(REQUEST_STATUSES)) % len(APPLICATIONS_IN_TURN)]


def _answers_of(pid: str, states: tuple[str, ...]) -> list[str]:
    """The answers of ``pid`` whose application is one of ``states``, by fqn, as they were written."""
    return [
        row["fqn"] for i in range(HELD_BY[pid][0])
        if (row := _request_row(pid, i))["status"] == REQUEST_ANSWERED and row["application"] in states
    ]


#: Answers open to the applier's judgement — what a pass reads (`claim_application._OPEN_STATES`).
OPEN_TO_JUDGEMENT = ("", *APPLICATIONS_IN_TURN[1:3])
#: The requests a record names to the applier: the world's project's first, of every status, and the other
#: project's — which a read of the world's project must find by their fqn and leave.
NAMED = (
    *(f"{PID}::claim-review/{i}" for i in range(60)), *(f"{OTHER_PID}::claim-review/{i}" for i in range(2, 62, 6)),
)


def _verdicts_asked() -> dict[str, Any]:
    """As a pass of `apply_answered_reviews` asks it."""
    return verdicts_params(
        PID, settled=[APPLICATION_APPLIED, APPLICATION_MISMATCHED], limit=claim_application.APPLY_LIMIT,
    )


def _named_asked() -> dict[str, Any]:
    return {**verdicts_params(PID, settled=[APPLICATION_APPLIED], limit=len(NAMED)), "fqns": list(NAMED)}


def _open_count_asked() -> dict[str, Any]:
    """As `apply_answered_reviews` asks it: how many of the project's answers are not judged yet."""
    return {"pid": PID, "answered": REQUEST_ANSWERED, "states": [""]}


async def _applier_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The health world, its answers in every state of their application; what each read must answer is known."""
    await _health_world(repo)
    open_answers = _answers_of(PID, OPEN_TO_JUDGEMENT)
    assert len(open_answers) > claim_application.APPLY_LIMIT, "a pass must meet more open answers than it judges"
    passed = await repo.query(VERDICTS_CYPHER, **_verdicts_asked())
    assert len(passed) == claim_application.APPLY_LIMIT and {r["fqn"] for r in passed} <= set(open_answers)
    named = await repo.query(NAMED_VERDICTS_CYPHER, **_named_asked())
    assert sorted(r["fqn"] for r in named) == sorted(set(NAMED) & set(open_answers))
    [count] = await repo.query(OPEN_COUNT_CYPHER, **_open_count_asked())
    assert count["n"] == len(_answers_of(PID, ("",)))
    return []


async def _verdicts_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    await _applier_world(repo)
    return [_verdicts_asked()]


async def _named_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    await _applier_world(repo)
    return [_named_asked()]


async def _open_count_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    await _applier_world(repo)
    return [_open_count_asked()]


def _taken_today(pid: str) -> int:
    """The requests of ``pid`` the day's spending finds by its seek — taken today, asked for or not."""
    return sum(1 for i in range(HELD_BY[pid][0]) if (_request_row(pid, i)["taken_at"] or "") >= DAY)


def _answered_holdouts_read(pid: str) -> int:
    """The held-out answers of ``pid`` the agreement reads in the index's order: the newest, at most the window."""
    return min(CARRY_AGREEMENT_WINDOW, sum(1 for i in range(HELD_BY[pid][0]) if _request_row(pid, i)["carry_agreed"]))


def _probe_row(pid: str, i: int) -> dict[str, Any]:
    """The ``i``-th calibration probe of ``pid``: taken today or the day before, some asked for before the take
    (the day's) and some after it (outside the budget)."""
    return {
        "fqn": f"{pid}::claim-review-probe/{i}", "project_id": pid, "status": REQUEST_STATUSES[i % 3],
        "taken_at": {0: TAKEN_TODAY, 1: TAKEN_TODAY, 2: TAKEN_THE_DAY_BEFORE}.get(i % 4),
        "requested_at": {0: ASKED_BEFORE_THE_TAKE, 1: ASKED_AFTER_THE_TAKE}.get(i % 5),
    }


def _spent_by_construction(pid: str) -> dict[str, Any]:
    """What `SPENT_CYPHER` must answer for ``pid`` on the health world, from the rows as they were written."""
    requests, probes = HELD_BY[pid]
    counted = [
        row for i in range(requests)
        if ((row := _request_row(pid, i))["taken_at"] or "") >= DAY and row["requested_at"] is None
    ]
    pairs = sum(1 for row in counted if row["task"] == KNOWLEDGE_REVIEW_TASK_PAIR)
    probes_today = sum(
        1 for i in range(probes)
        if ((row := _probe_row(pid, i))["taken_at"] or "") >= DAY
        and (row["requested_at"] is None or row["requested_at"] >= row["taken_at"])
    )
    return {"project_id": pid, "spent": len(counted) + probes_today, "probes_today": probes_today,
            "code_today": len(counted) - pairs, "pairs_today": pairs}


def _agreement_by_construction(pid: str) -> dict[str, Any]:
    """What `CARRY_AGREEMENT_CYPHER` must answer for ``pid``: its newest answered holdouts, at most the window."""
    answered = sorted(
        (row for i in range(HELD_BY[pid][0]) if (row := _request_row(pid, i))["carry_agreed"] is not None),
        key=lambda row: row["answered_at"], reverse=True,
    )[:CARRY_AGREEMENT_WINDOW]
    return {"project_id": pid, "answered": len(answered),
            "agreed": sum(1 for row in answered if row["carry_agreed"] == "true")}


async def _health_world(repo: Neo4jRepository) -> None:
    """The requests and probes of `HELD_BY`, written as their writers leave them — with `:Entity`, a status and a
    project from the statement that creates them."""
    for pid, (requests, probes) in HELD_BY.items():
        for label, count, row in ((REQUEST_LABEL, requests, _request_row), (PROBE_LABEL, probes, _probe_row)):
            for start in range(0, count, HEALTH_PAGE):
                await repo.query(
                    f"UNWIND $rows AS row CREATE (n:{label}:Entity:BaseEntity) SET n = row",
                    rows=[row(pid, i) for i in range(start, min(count, start + HEALTH_PAGE))],
                )


async def _answered_as_built(repo: Neo4jRepository, statement: str, params: dict[str, Any], want: list[Any]) -> None:
    got = sorted((dict(row) for row in await repo.query(statement, **params)), key=lambda row: row["project_id"])
    assert got == sorted(want, key=lambda row: row["project_id"]), (
        f"{statement_name(statement)} answered {got} on the health world, which holds {want} by construction"
    )


def _spent_params() -> dict[str, Any]:
    return {"pids": list(HELD_BY), "day": DAY}


def _agreement_params() -> dict[str, Any]:
    return {"pids": sorted(HELD_BY), "holdout": CARRY_HOLDOUT, "window": CARRY_AGREEMENT_WINDOW}


async def _spent_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The health world, and the day's spending of each project asked for in one statement, as the health asks."""
    await _health_world(repo)
    await _answered_as_built(repo, SPENT_CYPHER, _spent_params(), [_spent_by_construction(pid) for pid in HELD_BY])
    return [_spent_params()]


async def _agreement_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """The health world, and each project's agreement of its held-out carries asked for in one statement."""
    await _health_world(repo)
    want = [_agreement_by_construction(pid) for pid in HELD_BY]
    assert want[0]["answered"] == CARRY_AGREEMENT_WINDOW, "the world's project no longer fills the window it reads"
    await _answered_as_built(repo, CARRY_AGREEMENT_CYPHER, _agreement_params(), want)
    return [_agreement_params()]


def _to_pair_asked() -> dict[str, Any]:
    """What `entries_to_pair` asks the listing on every line, of the other project and once its entries are quiet."""
    return to_pair_params(OTHER_PID, QUIET_BY, PAIR_ENTRIES_PER_LISTING + 1)


def _to_pair_served_asked() -> dict[str, Any]:
    """The same of the listing on the lines a pass served: the other project's first `TO_PAIR_SERVED_LINES`, and a
    line of the world's own project under one of their names — not the asked project's, so it answers nothing."""
    theirs = [branch_fqn(OTHER_PID, OTHER_REPO, _feature(i)) for i in range(TO_PAIR_SERVED_LINES)]
    return {**_to_pair_asked(), "served": [*theirs, branch_fqn(PID, REPO, _feature(0))]}


async def _to_pair_world(repo: Neo4jRepository, asked: dict[str, Any]) -> list[dict[str, Any]]:
    """`_visible_world` — ten times the largest project's lines, beside another project's few hundred — and on each
    of the other project's first `TO_PAIR_ENTRIES` lines an entry written and anchored as the knowledge writer
    does, never compared there. The listing is asked for the OTHER project: the lines beside it are what a listing
    that sought no index reads."""
    await _visible_world(repo)
    for i in range(TO_PAIR_ENTRIES):
        fqn = f"{OTHER_PID}::knowledge/note/to-pair-{i}"
        await repo.upsert_node(
            ENTRY_LABEL, fqn, {"project_id": OTHER_PID, "title": fqn, "content_hash": "h1", "content": fqn},
        )
        anchor = BranchAnchor(repo_id=OTHER_REPO, branch=_feature(i), commit_sha=f"o{i}")
        anchored = await anchor_entry(repo, project_id=OTHER_PID, entry_fqn=fqn, anchors=[anchor])
        assert anchored.written == 1, anchored
    return [asked]


async def _to_pair_every_line_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    return await _to_pair_world(repo, _to_pair_asked())


async def _to_pair_served_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    return await _to_pair_world(repo, _to_pair_served_asked())


def _per_line_ceiling(statement: str) -> int:
    """The store accesses a read of every line may cost, from its form: what its properties cost a line, what a
    line costs beyond them, and nothing that grows with the number of lines per line."""
    reads = set(re.findall(r"\b(?:b|base|parent)\.\w+", statement))
    walks = statement.count("MATCH (b)") + statement.count("ANCHORED_IN")
    return PROJECT_LINES * (PER_PROPERTY * len(reads) + PER_LINE_SEEKS + PER_WALK * walks + PER_REPOSITORY)


def _a_read_of_the_lines(
    statement: str, index: str, params: dict[str, Any], *, rows: int, whole: bool = False,
) -> Subject:
    """A subject of `LINES_OF_A_PROJECT`; a read of ``whole`` the project's lines is held to a ceiling too."""
    return Subject(
        statement, index, _lines_of_a_project_world, on_empty=[params],
        labels=(*BRANCH_WRITES, ENTRY_LABEL, reader_bases.LINE_BASE_LABEL),
        forbids=(LABEL_SCAN,), rows=rows, ceiling=_per_line_ceiling(statement) if whole else None,
    )


@dataclass(frozen=True)
class Window:
    """What a windowed read of the health must find on the world of the week and its history: the rows its seek
    finds — the window's — and the rows it answers, both counted from the rows as they were written."""

    rows: int
    head_rows: int


@functools.cache
def _health_windows() -> dict[str, Window]:
    since = SINCE.isoformat()
    raised = obsoleted = answered = stock = 0
    # The health's rows come one record a project (KR-45): the answer is the projects with a row of health.
    health: set[str] = set()
    with_answers: set[str] = set()
    reasons: set[tuple[str, str]] = set()
    carried: set[str] = set()
    unchanged: set[str] = set()
    inactive: set[str] = set()
    for row in chain(week_requests(), history_requests()):
        pid, status, cause = row["project_id"], row["status"], row.get("cause", "")
        if row["raised_at"] >= since:
            raised += 1
            if not (status == REQUEST_OBSOLETE and cause):
                reasons.update((pid, reason) for reason in row["reasons"])
        if row.get("obsoleted_at", "") >= since:
            obsoleted += 1
            carried |= {pid} if row.get("carry") == CARRY_CARRIED else set()
            unchanged |= {pid} if cause == CAUSE_NO_FILE_CHANGED else set()
            inactive |= {pid} if cause.startswith(CAUSE_LINE_INACTIVE_OPENS) else set()
        answered += row.get("answered_at", "") >= since
        if status == REQUEST_ANSWERED:
            with_answers.add(pid)
            stock += row.get("application") in APPLICATION_STOCK
        ended = {REQUEST_ANSWERED: row.get("answered_at"), REQUEST_FAILED: row.get("cause_at")}.get(
            status, row.get("closed_at"),
        )
        if status in (REQUEST_PENDING, REQUEST_LEASED) or (status != REQUEST_OBSOLETE and (ended or "") >= since):
            health.add(pid)
    deltas = [row for row in chain(week_deltas(), history_deltas()) if row["applied_at"] >= since]
    measured = {row["project_id"] for row in deltas if row["tier"] == TIER_MEASURED and "undone_at" not in row}
    return {
        "claim-review-queue:raised-by-reason": Window(len(reasons), raised),
        "claim-review-queue:carried": Window(len(carried), obsoleted),
        "claim-review-queue:raises-closed": Window(len(unchanged), obsoleted),
        "claim-review-queue:lines-closed": Window(len(inactive), obsoleted),
        "claim-review-queue:checks-measured": Window(len(measured), len(deltas)),
        "claim-review-queue:health": Window(len(health), answered),
        "claim-review-queue:applications": Window(len(with_answers), stock),
    }


def _health_window(name: str) -> Window:
    return _health_windows()[name]


async def _no_world(repo: Neo4jRepository) -> list[dict[str, Any]]:
    """A health window has no world of its own: the windows are judged together on the week and its history."""
    raise AssertionError("the health read's windows are judged together, on the week and its history")


class _Asked(Neo4jRepository):
    """A repository that answers nothing and keeps what each statement was asked with — the health read's own
    parameters, so the gate cannot ask its windows for something the product never does."""

    def __init__(self) -> None:
        super().__init__(driver=None)
        self.asked: dict[str, tuple[str, dict[str, Any]]] = {}

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params are dynamic
        self.asked[statement_name(cypher)] = (cypher, params)
        return []


async def _health_asks() -> dict[str, tuple[str, dict[str, Any]]]:
    asked = _Asked()
    await knowledge_review_health(asked, now=HEALTH_NOW)
    return asked.asked


SUBJECTS = {
    "claim-reviews:replaced-from": Subject(
        REPLACED_FROM_CYPHER, "c:KnowledgeClaim(fqn)", _replaced_from_world,
        on_empty=[{"claim_fqns": [f"{PID}::claim/none"]}],
        labels=(ENTRY_LABEL, *BRANCH_WRITES, DELTA_LABEL, "File", "Function"), rows=REPLACED_POSITIONS,
    ),
    "claim-reviews:raise": Subject(
        RAISE_CYPHER, "old:ClaimReviewRequest(project_id, entry_fqn)", _raise_world,
        on_empty=_raise_batches([_spec(0, "s0")], "2026-10-28T00:00:00+00:00"),
        labels=(ENTRY_LABEL, *BRANCH_WRITES, DELTA_LABEL, "Function"),
    ),
    "claim-reviews:close-out-of-scope": Subject(
        CLOSE_OUT_OF_SCOPE_CYPHER, "r:ClaimReviewRequest(project_id, status)", _close_out_world,
        on_empty=[_close_out_of_scope_params(PID, "2026-10-28T00:00:00+00:00")],
        labels=(ENTRY_LABEL, *BRANCH_WRITES, DELTA_LABEL, "Function"), forbids=(FROM_THE_LINE, REQUEST_CACHED),
        drawn=_close_out_dismissal,
    ),
    "branches:visible": Subject(
        VISIBLE_BRANCHES, "me:Branch(project_id, name)", _visible_world,
        on_empty=[_reader_on(_feature(0))], labels=(*BRANCH_WRITES, "KnowledgeReviewState"), forbids=(LABEL_SCAN,),
    ),
    "branches:list": _a_read_of_the_lines(
        LIST_BRANCHES, "b:Branch(project_id, name)", {"project_id": PID}, rows=PROJECT_LINES, whole=True,
    ),
    "branches:stale-overlays": _a_read_of_the_lines(
        STALE_OVERLAYS, "b:Branch(project_id, name)",
        {"project_id": PID, "repo_id": "", "deleted": BRANCH_STATUS_DELETED, "active": BRANCH_STATUS_ACTIVE},
        rows=LINES + len(SIBLING_REPOS), whole=True,
    ),
    "branches:defaults": _a_read_of_the_lines(
        DEFAULT_BRANCHES, "b:Branch(project_id, name)", {"project_id": PID, "deleted": BRANCH_STATUS_DELETED},
        rows=1 + len(SIBLING_REPOS),
    ),
    "branches:existing": _a_read_of_the_lines(
        EXISTING_BRANCHES, "b:Branch(project_id, name)", {"project_id": PID, "repo_id": REPO}, rows=LINES + 1,
    ),
    "branches:parent-edges": _a_read_of_the_lines(
        PARENT_EDGES, "c:Branch(project_id, name)", {"project_id": PID, "repo_id": REPO}, rows=LINES,
    ),
    "branches:get-overlay-sha": _a_read_of_the_lines(
        GET_OVERLAY_SHA, "base:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "name": _feature(0)}, rows=1,
    ),
    "anchors:stale-incarnation": _a_read_of_the_lines(
        STALE_ANCHORS, "b:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "deleted": BRANCH_STATUS_DELETED, "pending": ANCHOR_PENDING},
        rows=STALE_INCARNATION_ANCHORS,
    ),
    "anchors:complete-with-tips": _a_read_of_the_lines(
        COMPLETE_ANCHORS_WITH_TIPS, "b:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "pending": ANCHOR_PENDING, "anchored": ANCHOR_ANCHORED}, rows=1,
    ),
    "anchor-points:migrate": _a_read_of_the_lines(
        anchor_points.MIGRATE_CYPHER, "b:Branch(project_id, name)", {"project_id": PID, "repo_id": REPO}, rows=1,
    ),
    "anchor-points:settle": _a_read_of_the_lines(
        anchor_points.SETTLE_CYPHER, "b:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "cutoff": "2026-11-10T00:00:00+00:00"}, rows=1,
    ),
    "anchor-points:unplaced": _a_read_of_the_lines(
        anchor_points.UNPLACED_CYPHER, "b:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "limit": anchor_points.UNPLACED_LIMIT}, rows=1,
    ),
    "line-cutoffs:forks": _a_read_of_the_lines(
        line_cutoffs.FORKS_CYPHER, "x:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "limit": line_cutoffs.CUTOFFS_LIMIT}, rows=LINE_CUTOFF_FORKS,
    ),
    "line-cutoffs:merges": _a_read_of_the_lines(
        line_cutoffs.MERGES_CYPHER, "t:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "limit": line_cutoffs.CUTOFFS_LIMIT}, rows=LINE_CUTOFF_MERGES,
    ),
    "reader-bases:unsettled": _a_read_of_the_lines(
        reader_bases.UNSETTLED_CYPHER, "b:Branch(project_id, name)",
        {"project_id": PID, "repo_id": REPO, "limit": reader_bases.BASES_LIMIT}, rows=READER_BASES,
    ),
    "knowledge-review-fixtures:default-lines": _a_read_of_the_lines(
        DEFAULT_LINES_CYPHER, "b:Branch(project_id, name)", {"pid": PID, "active": BRANCH_STATUS_ACTIVE},
        rows=1 + len(SIBLING_REPOS),
    ),
    "knowledge:branch-overlays": _a_read_of_the_lines(
        knowledge_counting._BRANCH_OVERLAYS_CYPHER, "b:Branch(project_id, name)",  # noqa: SLF001
        {"pid": PID, "active": BRANCH_STATUS_ACTIVE}, rows=LINES_WITH_AN_OVERLAY,
    ),
    "claim-measuring:still-pending": _a_read_of_the_lines(
        STILL_PENDING_CYPHER, "b:Branch(project_id, name)",
        {"pid": PID, "active": BRANCH_STATUS_ACTIVE, "unknown": UNKNOWN_IN_JSON}, rows=1,
    ),
    "claim-measuring:pending": _a_read_of_the_lines(
        PENDING_CYPHER, "b:Branch(project_id, name)",
        {"pid": PID, "active": BRANCH_STATUS_ACTIVE, "unknown": UNKNOWN_IN_JSON, "leased": REQUEST_LEASED,
         "limit": PENDING_CHECKS_PER_PASS}, rows=1,
    ),
    "claim-review-queue:spent": Subject(
        SPENT_CYPHER, "r:ClaimReviewRequest(project_id, taken_at)", _spent_world, on_empty=[_spent_params()],
        labels=(PROBE_LABEL,), forbids=(LABEL_SCAN,), rows=len(HELD_BY),
        head_rows=sum(_taken_today(pid) for pid in HELD_BY),
    ),
    "claim-carry:agreement": Subject(
        CARRY_AGREEMENT_CYPHER, "r:ClaimReviewRequest(project_id, carry, answered_at)", _agreement_world,
        on_empty=[_agreement_params()], forbids=(LABEL_SCAN,), rows=len(HELD_BY),
        head_rows=sum(_answered_holdouts_read(pid) for pid in HELD_BY),
    ),
    # The applier's reads (KR-45), on the health world with every state of application: a pass finds the project's
    # open answers by their state, not every answer it has; the named ones by their fqn; the count left the same way.
    "claim-application:verdicts": Subject(
        VERDICTS_CYPHER, "r:ClaimReviewRequest(project_id, application)", _verdicts_world,
        on_empty=[_verdicts_asked()], labels=(PROBE_LABEL,), forbids=(LABEL_SCAN,),
        rows=claim_application.APPLY_LIMIT, head_rows=len(_answers_of(PID, OPEN_TO_JUDGEMENT)),
    ),
    "claim-application:verdicts-named": Subject(
        NAMED_VERDICTS_CYPHER, "r:ClaimReviewRequest(fqn)", _named_world, on_empty=[_named_asked()],
        labels=(PROBE_LABEL,), forbids=(LABEL_SCAN,),
        rows=len(set(NAMED) & set(_answers_of(PID, OPEN_TO_JUDGEMENT))), head_rows=len(NAMED),
    ),
    "claim-application:open-count": Subject(
        OPEN_COUNT_CYPHER, "r:ClaimReviewRequest(project_id, application)", _open_count_world,
        on_empty=[_open_count_asked()], labels=(PROBE_LABEL,), forbids=(LABEL_SCAN,), rows=1,
        head_rows=len(_answers_of(PID, ("",))),
    ),
    # The health read's windows (KR-40), judged together on one world: the week and the history behind it. Their
    # parameters are the health read's own, asked of it when the test runs (`_health_asks`).
    **{
        name: Subject(
            statement, index, _no_world, on_empty=[],
            labels=(PROBE_LABEL, DELTA_LABEL, COMPARISON_LABEL, "KnowledgeReviewState"),
            forbids=HEALTH_FORBIDS.get(name, (LABEL_SCAN,)), rows=_health_window(name).rows,
            head_rows=_health_window(name).head_rows,
        )
        for name, (statement, index) in HEALTH_WINDOW_STATEMENTS.items()
    },
    "knowledge-review-calibration:code-holds": Subject(
        CODE_HOLDS_CYPHER, "k:KnowledgeEntry(project_id, content_hash)", _code_holds_world,
        on_empty=[code_holds_params(BASE_PID, exclude=[], prefer=[])],
        labels=(ENTRY_LABEL, *BRANCH_WRITES, "Function", "KnowledgeReviewState"),
        forbids=(LABEL_SCAN,), rows=CODE_HOLDS_SCAN,
    ),
    # A seek may still hold every project's lines (a range of projects), and answers the same here: each line read
    # is a store access, so a listing costing fewer than the `LINES` standing beside its project did not read them all.
    "claim-reviews:to-pair": Subject(
        TO_PAIR_CYPHER, "b:Branch(project_id, name)", _to_pair_every_line_world, on_empty=[_to_pair_asked()],
        labels=(*BRANCH_WRITES, ENTRY_LABEL, "KnowledgeReviewState"), forbids=(LABEL_SCAN,), rows=TO_PAIR_ENTRIES,
        ceiling=LINES,
    ),
    "claim-reviews:oversized": Subject(
        OVERSIZED_CYPHER, "k:KnowledgeEntry(project_id, content_chars)", _oversized_world,
        on_empty=[_oversized_params(PID, "2026-11-16T00:00:00+00:00")], labels=(ENTRY_LABEL, "KnowledgeReviewState"),
        forbids=(LABEL_SCAN,), rows=1, head_rows=OVERSIZED_LONG,
    ),
    # Every file of the project carries a path, so the seek finds every one of them and nothing of the other project.
    "requirement-coverage:tests": Subject(
        requirement_coverage.TESTS_CYPHER, "f:File(project_id, path)", _requirement_tests_world,
        on_empty=[_requirement_tests_asked()], labels=("File",), forbids=(LABEL_SCAN,), rows=1,
        head_rows=TEN_TIMES_FILES,
    ),
    # The project's entries carry a hash from their writer, so the seek finds every one and nothing of the other's.
    "requirement-coverage:requirements": Subject(
        requirement_coverage.REQUIREMENTS_CYPHER, "k:KnowledgeEntry(project_id, content_hash)",
        _coverage_world(_requirements_asked), on_empty=[_requirements_asked()], labels=(ENTRY_LABEL,),
        forbids=(LABEL_SCAN, INDEX_SCAN), rows=COVERAGE_REQUIREMENTS, head_rows=COVERAGE_SOUGHT,
    ),
    "requirement-coverage:items": Subject(
        requirement_coverage.ITEMS_CYPHER, "k:KnowledgeEntry(project_id, content_hash)",
        _coverage_world(_items_asked), on_empty=[_items_asked()], labels=(ENTRY_LABEL,),
        forbids=(LABEL_SCAN, INDEX_SCAN), rows=COVERAGE_ITEMS, head_rows=COVERAGE_SOUGHT,
    ),
    "knowledge:requirement-number-holders": Subject(
        knowledge_rows.REQUIREMENT_NUMBER_HOLDERS_CYPHER, "k:KnowledgeEntry(project_id, content_hash)",
        _coverage_world(_holders_asked), on_empty=[_holders_asked()], labels=(ENTRY_LABEL,),
        forbids=(LABEL_SCAN, INDEX_SCAN), rows=HELD_NUMBER_STARTS, head_rows=COVERAGE_SOUGHT,
    ),
    # Every entry of the project carries a hash from its writer, so the seek finds every one and nothing of the
    # other's; the entries come back collected, one record whatever their number.
    "knowledge:titles": Subject(
        _titles_statement(), "k:KnowledgeEntry(project_id, content_hash)", _coverage_world(_titles_asked),
        on_empty=[_titles_asked()], labels=(ENTRY_LABEL,), forbids=(LABEL_SCAN, INDEX_SCAN), rows=1,
        head_rows=COVERAGE_SOUGHT,
    ),
    # The revisions' twin of the titles read (BR-4.5b-3b): the same seek and selection, only entries with revisions
    # expanded — the world has none, so the answer is one empty record whatever the project's size.
    "knowledge:revision-titles": Subject(
        _revision_titles_statement(), "k:KnowledgeEntry(project_id, content_hash)", _coverage_world(_titles_asked),
        on_empty=[_titles_asked()], labels=(ENTRY_LABEL,), forbids=(LABEL_SCAN, INDEX_SCAN), rows=1,
        head_rows=COVERAGE_SOUGHT,
    ),
    "claim-reviews:to-pair-served": Subject(
        TO_PAIR_SERVED_CYPHER, "b:Branch(fqn)", _to_pair_served_world, on_empty=[_to_pair_served_asked()],
        labels=(*BRANCH_WRITES, ENTRY_LABEL, "KnowledgeReviewState"), forbids=(LABEL_SCAN,),
        rows=TO_PAIR_SERVED_LINES, ceiling=LINES,
    ),
}


def test_the_statements_kr_22_pinned_are_pinned_and_each_says_how_it_runs() -> None:
    pinned = pinned_statements()
    assert not set(PINNED) - set(pinned), (
        f"{sorted(set(PINNED) - set(pinned))} no longer pin an index seek — their plan follows the store's "
        "statistics again (KR-22)"
    )
    assert not set(pinned) - set(SUBJECTS), (
        f"{sorted(set(pinned) - set(SUBJECTS))} pin an index seek and this gate cannot run them: give each a "
        "Subject — its world, its batches, the index it must seek"
    )


def test_each_lookup_of_a_project_s_lines_says_how_it_seeks() -> None:
    """What neither the statement's name nor its plan can hold: with the name asked about, the planner seeks with
    no hint as well, so a hint taken off one of a statement's two lookups would pass both."""
    for name in LINES_OF_A_PROJECT:
        statement = SUBJECTS[name].statement
        lookups = [
            variable for variable, shape in re.findall(r"\((\w+):Branch \{([^}]*)\}\)", statement)
            if "project_id" in shape and "name:" not in shape
        ]
        assert lookups, f"{name} no longer looks up a project's lines, and this gate reads it for nothing"
        for variable in lookups:
            hint = f"USING INDEX SEEK {variable}:Branch(project_id, name)"
            assert hint in statement, f"{name}: {variable} is not pinned"
            assert f"{variable}.name IS NOT NULL" in statement, f"{name}: nothing lets {variable} seek by its name"


def test_each_lookup_of_a_project_s_requests_says_how_it_seeks() -> None:
    """What the plan cannot hold either (KR-38): once every property of a composite index is spoken of, the planner
    seeks the requests of a project with no hint as well, so a hint taken off one of `spent`'s two lookups would pass
    the plan. Each lookup pins the index of its subject's form (KR-40: the day's spending by `(project_id,
    taken_at)`, the carry's agreement by `(project_id, carry, answered_at)`) and speaks of each of its properties —
    a composite index is not taken for a lookup silent about one of them."""
    for name in REQUESTS_OF_A_PROJECT:
        statement = SUBJECTS[name].statement
        properties = SUBJECTS[name].index.partition("(")[2].rstrip(")")
        lookups = re.findall(rf"MATCH \((\w+):({REQUEST_LABEL}|{PROBE_LABEL})\)", statement)
        assert lookups, f"{name} no longer looks up a project's requests, and this gate reads it for nothing"
        for variable, label in lookups:
            assert f"USING INDEX SEEK {variable}:{label}({properties})" in statement, (
                f"{name}: {variable} is not pinned to ({properties})"
            )
            for prop in properties.split(", "):
                assert re.search(rf"\b{variable}\.{prop}\b", statement), (
                    f"{name}: {variable} says nothing of {prop}, and the composite index is not taken without it"
                )


def _plan_of(lines: tuple[str, ...]) -> Ran:
    """A `Ran` holding ``lines`` as its statement's plan — what the judge reads, with no store."""
    return Ran((lines,), 0, (), Counter(dict.fromkeys(lines, 0)))


def test_the_judge_names_the_plan_that_cached_the_request_s_properties() -> None:
    forbids = SUBJECTS["claim-reviews:close-out-of-scope"].forbids
    held = _plan_of(PLAN_THAT_CACHED_THE_REQUEST).holding(forbids)
    assert held == ["CacheProperties@neo4j r.line_fqn, r.entry_fqn 0"], (
        f"the close-out's known floating plan is not named: {held}"
    )
    ordinary = tuple(line for line in PLAN_THAT_CACHED_THE_REQUEST if not line.startswith("CacheProperties"))
    assert not _plan_of(ordinary).holding(forbids), "the ordinary plan of the close-out is named as forbidden"
    assert replace(_plan_of(PLAN_THAT_CACHED_THE_REQUEST), drawn=Counter({"Filter@neo4j k": 0})).holding(forbids), (
        "a plan drawn for a subquery hides what the statement's own plan holds"
    )


def test_the_close_out_reads_each_property_of_a_request_once() -> None:
    """The head reads what the expressions need into one map; past it nothing reads ``r``, so the
    planner has no property of the request to cache — whatever the statistics, whichever store. What
    the live plan cannot show: in the gate's world the old head planned no `CacheProperties` either."""
    _, _, past_the_seek = CLOSE_OUT_OF_SCOPE_CYPHER.partition("AND r.status = $pending")
    head, _, rest = past_the_seek.partition("OPTIONAL MATCH")
    assert re.fullmatch(r"\s*WITH r, r \{[^}]*\} AS \w+\s*", head), (
        f"the close-out's head does not read the request's properties into one map: {head!r}"
    )
    reads = re.findall(r"\br\.\w+", re.sub(r"SET r\.status = .*", "", rest))
    assert not reads, f"the close-out reads {reads} past its head — properties a planner may cache again"
    # A key the map does not hold reads as null, with no error: the request would simply stop closing.
    read_into_the_map = set(re.findall(r"\.(\w+)", head))
    alias = head.split(" AS ")[-1].strip()
    read_off_the_map = set(re.findall(rf"\b{alias}\.(\w+)", rest))
    assert read_off_the_map == read_into_the_map, (
        f"the close-out's map holds {sorted(read_into_the_map)} and its expressions read "
        f"{sorted(read_off_the_map)}"
    )


#: The index an operator reads, as its plan line names it: the label and the properties. The variable is left out —
#: a spelling renames it — and so is a closing bracket the line's width may have cut.
INDEX_READ = re.compile(r"\bINDEX \w+:(\w+\([^)]*)")


def _operator(line: str) -> str:
    name = line.split(" ", 1)[0].partition("@")[0]
    index = INDEX_READ.search(line)
    return f"{name} {index.group(1)})" if index else name


def _form(plan: Iterable[str]) -> tuple[str, ...]:
    """A plan's form: its operators by name, each with the index it reads where it reads one, in the plan's order —
    what two spellings of one statement share. The same operators over another index are another form: on an empty
    sample the planner ties between two indexes of one label as it does between a seek and a union."""
    return tuple(_operator(line) for line in plan)


def _spellings(subject: Subject) -> list[tuple[str, str]]:
    """``subject``'s statement and its renamings — every variable its index hints name, all at once, under
    `SPELLINGS` - 1 other names — each with the index as that spelling names it. The variables are read off the
    statement: no table says which, and a tie stands over whichever seek its disjunction is beside (KR-62)."""
    names = list(dict.fromkeys(re.findall(r"USING INDEX SEEK (\w+):", subject.statement)))
    assert names, "a statement with no index hint names no variable to respell"
    variables = re.compile(rf"(?<![:$.\w])({'|'.join(map(re.escape, names))})\b")

    def renamed(text: str, i: int) -> str:
        return variables.sub(lambda variable: f"{variable.group(1)}{i}", text)

    return [(subject.statement, subject.index), *(
        (renamed(subject.statement, i), renamed(subject.index, i)) for i in range(1, SPELLINGS)
    )]


async def _explained(
    driver: AsyncDriver, statement: str, params: dict[str, Any], *, options: str = "",
) -> Mapping[str, Any]:
    """The plan ``statement`` is given in the state the statistics are in — planned, not run."""
    async with driver.session(database="neo4j") as session:
        explained = cast("LiteralString", f"{options}EXPLAIN {statement}")
        result = await session.run(explained, with_reading_posture(params))
        planned = (await result.consume()).plan
    assert planned, "EXPLAIN returned no plan"
    return planned


def _estimated_rows(plan: Mapping[str, Any], index: str) -> list[float]:
    """The rows the planner expects of each seek of ``index`` in ``plan``."""
    line = plan_operators({**plan, "children": ()})[0]
    here = [float(plan["args"]["EstimatedRows"])] if line.startswith("NodeIndexSeek") and index in line else []
    return here + [rows for child in plan.get("children", ()) for rows in _estimated_rows(child, index)]


@dataclass(frozen=True)
class Planned:
    """A form the planner gave a statement while its index's sample was empty."""

    form: tuple[str, ...]
    #: The spelling run for it: the statement itself where it took this form, else the first renaming that did.
    statement: str
    #: The subject's index as that spelling names it.
    index: str
    #: How many of the `SPELLINGS` took it.
    spellings: int = 1

    def __str__(self) -> str:
        return f"{self.spellings} of {SPELLINGS} spellings: {' < '.join(self.form)}"


@dataclass(frozen=True)
class Judged:
    """One form of a statement in both states of the statistics. A run is None where it was not made — its plan
    held what it must not — or was stopped."""

    planned: Planned
    stale: Ran | None = None
    fresh: Ran | None = None
    #: What was wrong on the way to the two runs, before either is judged.
    wrong: tuple[str, ...] = ()


class RescuedRefusal(UserWarning):
    """The empty-sample arm found an index of a wiped store still sampled over rows, resampled it by force and went on
    (KR-70) — a refusal to judge that did not happen. How often the case comes is read off these lines."""


class CachedElsewhere(UserWarning):
    """The plan that ran under `HELD_PLAN` is the one planned on the empty sample but for where — or how many — its
    `CacheProperties` stand: the planner's choice, no hint reaches it, and the gate does not judge it (KR-70)."""


#: How long the empty-sample arm waits for the indexes it resampled by force to give the empty sample a wiped store
#: owes them, and how often it reads them meanwhile (KR-70) — the server takes a resampling as a job of its own.
RESAMPLE_WITHIN_S = 60.0
RESAMPLE_POLL_S = 0.5


def _sampled(index: Mapping[str, Any]) -> str:
    return f"{index.get('labels') or index.get('relationshipTypes')}{index.get('properties')}: {index['totalSize']}"


async def _samples_over_rows(repo: Neo4jRepository) -> list[Mapping[str, Any]]:
    """The indexes whose last sample was taken over rows, as the store's counts give them."""
    counts = await repo.query("CALL db.stats.retrieve('GRAPH COUNTS') YIELD data RETURN data")
    return [index for index in counts[0]["data"]["indexes"] if index["totalSize"]]


async def _sampled_over_rows(repo: Neo4jRepository) -> list[str]:
    """The indexes whose last sample was taken over rows, each with how many — none on a store wiped and sampled
    again. A seek's estimate cannot say it: over an empty store it is no rows, whatever the sample holds."""
    return sorted(_sampled(index) for index in await _samples_over_rows(repo))


async def _index_names(repo: Neo4jRepository, samples: Iterable[Mapping[str, Any]]) -> list[str]:
    """The names of the indexes ``samples`` describe — by label or type, properties and kind."""
    def key(labels: Any, properties: Any, kind: Any) -> tuple[Any, ...]:  # noqa: ANN401 — the store's own values
        return tuple(labels or ()), tuple(properties or ()), kind

    wanted = {
        key(sample.get("labels") or sample.get("relationshipTypes"), sample.get("properties"), sample.get("indexType"))
        for sample in samples
    }
    shown = await repo.query("SHOW INDEXES YIELD name, labelsOrTypes, properties, type RETURN *")
    return sorted(row["name"] for row in shown if key(row["labelsOrTypes"], row["properties"], row["type"]) in wanted)


@dataclass(frozen=True)
class EmptySample:
    """The samples a wiped store's indexes hold before a world exists: those still taken over rows — the refusal to
    judge, where any is left — and what the arm did to empty them."""

    left: list[str]
    done: str = ""


async def _an_empty_sample(
    repo: Neo4jRepository, *, within: float = RESAMPLE_WITHIN_S, poll: float = RESAMPLE_POLL_S,
) -> EmptySample:
    """The sample this gate plans on, made empty where the store left one over rows (KR-70). What it does not do: say
    why a wiped store kept that sample — `db.prepareForReplanning` resamples only an index whose count of updates
    since its sample is past a share of its size, and that cause is not established — nor pass an index that stays
    sampled over rows: that is still the refusal. Each such index is resampled by force (`db.resampleIndex`, which
    does not look at the count), and the samples read again until they are empty or ``within`` seconds pass; a rescue
    is said (`RescuedRefusal`)."""
    over = await _samples_over_rows(repo)
    if not over:
        return EmptySample([])
    before = sorted(_sampled(index) for index in over)
    names = await _index_names(repo, over)
    started = time.monotonic()
    for index in names:
        await repo.query("CALL db.resampleIndex($name)", name=index)
    while (left := await _sampled_over_rows(repo)) and time.monotonic() - started < within:
        await asyncio.sleep(poll)
    done = f"{names} resampled by force, {time.monotonic() - started:.1f} s"
    if left:
        return EmptySample(left, f"{done}: still sampled over rows past {within} s")
    warnings.warn(RescuedRefusal(f"the wiped store's indexes held samples over rows — {before} — emptied: {done}"),
                  stacklevel=2)
    return EmptySample([], done)


async def _planned_on_the_empty_sample(
    driver: AsyncDriver, name: str, subject: Subject, sampled: EmptySample,
) -> tuple[list[Planned], list[str]]:
    """Every form the planner gives ``subject`` over its spellings, the statement's own first — and what makes
    the planning no measurement: indexes ``sampled`` over rows, a renaming that left the statement as it was, or a
    seek of its index expected to find a row or more, which is a store that holds something."""
    spellings = _spellings(subject)
    wrong: list[str] = [
        f"{name}: before its world exists the store's indexes hold samples taken over rows — {sampled.left} — and a "
        f"statement planned now is not planned on the empty sample this gate names ({sampled.done})",
    ] if sampled.left else []
    distinct = len({statement for statement, _ in spellings})
    if distinct < SPELLINGS:
        wrong.append(
            f"{name}: renaming its variable left {SPELLINGS - distinct} of its {SPELLINGS} spellings the same "
            "statement — one spelling would be planned and counted as many",
        )
    forms: dict[tuple[str, ...], Planned] = {}
    for i, (statement, index) in enumerate(spellings):
        plan = await _explained(driver, statement, subject.on_empty[0])
        if i == 0 and any(rows >= 1 for rows in _estimated_rows(plan, index)):
            wrong.append(
                f"{name}: before its world exists its seek of {index} is expected to find "
                f"{_estimated_rows(plan, index)} rows — the index's sample is not the empty one, and the state "
                "this gate plans in is not the state it names",
            )
        form = _form(plan_operators(plan))
        forms[form] = replace(forms[form], spellings=forms[form].spellings + 1) if form in forms else Planned(
            form, statement, index,
        )
    return list(forms.values()), wrong


#: The operator whose place a plan's form is compared without (KR-70): the planner puts it where it likes, no hint
#: reaches it (`knowledge/note/8b7eb692271249c7a675a72c2b63b453`), and the cost it moves is judged by the accesses.
CACHE_OPERATOR = "CacheProperties"


def _uncached(form: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(operator for operator in form if operator != CACHE_OPERATOR)


def _cached_at(form: tuple[str, ...]) -> list[str]:
    """Where ``form`` caches, each as its place in the form and the operator above it."""
    return [
        f"#{i} under {form[i - 1] if i else 'nothing'}" for i, operator in enumerate(form) if operator == CACHE_OPERATOR
    ]


def _ran_another_plan(name: str, planned: Planned, ran: Ran) -> list[str]:
    """Red where the state that holds the empty sample's plan ran another one: the plan cache gave it up, and
    what ran was planned on the statistics of the moment. Where the two differ only in where or how many
    `CacheProperties` stand it is the same plan, said rather than red (`CachedElsewhere`)."""
    wrong: list[str] = []
    for form in dict.fromkeys(_form(plan) for plan in ran.plans):
        if form == planned.form:
            continue
        if _uncached(form) == _uncached(planned.form):
            warnings.warn(CachedElsewhere(
                f"{name}: ran the plan made on the empty sample with its {CACHE_OPERATOR} elsewhere — planned at "
                f"{_cached_at(planned.form)}, ran at {_cached_at(form)}",
            ), stacklevel=2)
            continue
        wrong.append(
            f"{name}: planned {' < '.join(planned.form)} on the empty sample and ran {' < '.join(form)} — the state "
            "that holds that plan ran another one",
        )
    return wrong


async def _indexes(repo: Neo4jRepository) -> set[str]:
    return {str(row["name"]) for row in await repo.query("SHOW INDEXES YIELD name RETURN name")}


async def _read(
    driver: AsyncDriver, name: str, subject: Subject, planned: Planned, batches: list[dict[str, Any]], *,
    held: bool, bound: float | None,
) -> tuple[Ran | None, list[str]]:
    """One form's spelling run over ``batches`` in the state the statistics are in — ``held``: on the plan made
    on the empty sample, and red if another one ran. Under a ``bound`` its plan is read first (`_judged_read`)."""
    options = HELD_PLAN if held else ""
    if bound is None:
        ran, wrong = await _ran(driver, planned.statement, batches, options=options), []
    else:
        ran, wrong = await _judged_read(
            driver, name, replace(subject, statement=planned.statement, on_empty=batches), options=options,
            bound=bound,
        )
    if ran is None:
        return None, wrong
    if subject.drawn is not None:
        ran = replace(ran, drawn=(await _ran(driver, subject.drawn(), batches, options=options)).by_operator)
    return ran, wrong + (_ran_another_plan(name, planned, ran) if held else [])


#: A property read as `alias.key` in a statement's text.
_KEY_READ = re.compile(r"\b[a-z_]\w*\.([a-z_]\w*)\b")


async def _hold_the_keys_read(repo: Neo4jRepository, subjects: Mapping[str, Subject]) -> None:
    """Give the store a token for every property key the statements read, before anything is planned.

    A plan made while a key has no token resolves the key's name on every row it reads, so the arm "planned
    on an empty store" paid for keys this test's store had not seen yet — 13 to 19 of them for the reads of
    every line, about half their accesses (2026-12-03: `branches:existing` 961 680 against 467 847 resampled,
    red at a factor of 2.06; the run before, with a test ahead of it that wrote those keys, green). Whether the
    token was there depended on which tests ran first in the shared container. The stand holds every one of
    these keys (KR-24), so the arm now measures what it is for — a plan made on empty STATISTICS — and not the
    order of the run. Tokens outlive `_wipe`; creating one that exists is a no-op."""
    keys = sorted({key for subject in subjects.values() for key in _KEY_READ.findall(subject.statement)})
    for key in keys:
        await repo.query("CALL db.createProperty($key)", key=key)


async def _states(
    repo: Neo4jRepository, driver: AsyncDriver, subjects: Mapping[str, Subject], labels: tuple[str, ...],
    build: Callable[[], Awaitable[Mapping[str, list[dict[str, Any]]]]], *, bound: float | None = None,
) -> dict[str, list[Judged]]:
    """Each statement planned on an empty store — in every spelling, and once more for each form the planner gave
    it — then each form run on the world ``build`` lays down after: on that very plan (`HELD_PLAN`), and again
    after the statistics were resampled. The statement's own form comes first.

    The schema is the one the product's write path gives these labels before it writes them
    (`Neo4jRepository.write_transaction` ensures each label's fqn index), online before anything is
    planned: a store with an index missing measures the schema, not the plan — and an index the world
    creates later drops the plans made here, which is red."""
    await _wipe(repo)
    async with repo.write_transaction(CLAIM_LABEL, REQUEST_LABEL, *labels):
        pass
    await _hold_the_keys_read(repo, subjects)
    await repo.query("CALL db.awaitIndexes(300)")
    await repo.query("CALL db.prepareForReplanning()")
    schema = await _indexes(repo)
    sampled = await _an_empty_sample(repo)
    judged: dict[str, list[Judged]] = {}
    for name, subject in subjects.items():
        planned, wrong = await _planned_on_the_empty_sample(driver, name, subject, sampled)
        for form in planned:
            await _ran(driver, form.statement, subject.on_empty)
        if subject.drawn is not None:
            await _ran(driver, subject.drawn(), subject.on_empty)
        judged[name] = [Judged(form, wrong=tuple(wrong) if form is planned[0] else ()) for form in planned]
    batches = await build()
    created = sorted(await _indexes(repo) - schema)
    # Read off the repository, which is this test's own: an index a test before this one left in the store is not
    # created again, and the labels would pass undeclared in the file and fail in a run of the one case.
    undeclared = sorted(repo._indexed_labels - {CLAIM_LABEL, REQUEST_LABEL, *labels})  # noqa: SLF001
    for name in subjects if created or undeclared else ():
        judged[name][0] = replace(judged[name][0], wrong=(*judged[name][0].wrong, (
            f"{name}: its world wrote the labels {undeclared} it did not declare — where the store has not seen "
            f"them their fqn indexes are created after the statement was planned (here: {created}), and a schema "
            "change drops every cached plan, so the plan made on the empty sample is not the one that ran; "
            "`labels` must name every label the world writes"
        )))
    for held in (True, False):
        if not held:
            await repo.query("CALL db.prepareForReplanning()")
        for name, subject in subjects.items():
            for i, form in enumerate(judged[name]):
                ran, wrong = await _read(driver, name, subject, form.planned, batches[name], held=held, bound=bound)
                form = replace(form, wrong=(*form.wrong, *wrong))
                judged[name][i] = replace(form, stale=ran) if held else replace(form, fresh=ran)
    return judged


def _measured(name: str, stale: Ran, fresh: Ran) -> None:
    print(  # noqa: T201 — the measurement this gate exists to take, read with -s
        f"\n{name}: planned on an empty store {stale.db_hits} db hits, after resampling {fresh.db_hits}; "
        f"answer rows {len(stale.answer)} / {len(fresh.answer)}"
        + (f": {list(stale.answer)}" if len(stale.answer) == 1 else "")
        + (f"; tokens the store never held {len(stale.unknown_tokens)}" if stale.unknown_tokens else ""),
    )


def _unasked_unions(statement: str, ran: Ran) -> list[str]:
    """The union operators of ``ran``'s plan and of its drawn plan, with their accesses — none where ``statement``
    asks for a union. A comment line asks for nothing: the statement's tag line is read past."""
    text = "\n".join(line for line in statement.splitlines() if not line.lstrip().startswith("//"))
    if ASKS_FOR_A_UNION.search(text):
        return []
    plan = {**ran.by_operator, **ran.drawn}
    return [f"{op} {hits}" for op, hits in plan.items() if UNION_OPERATOR in op.split(" ", 1)[0].partition("@")[0]]


def _what_is_wrong(name: str, subject: Subject, stale: Ran, fresh: Ran) -> list[str]:
    """Every way the two runs of a pinned statement fail the gate, each said with its numbers."""
    wrong: list[str] = []
    for state, ran in (("planned on an empty store", stale), ("after resampling", fresh)):
        if not ran.seeks(subject.index):
            wrong.append(
                f"{name}, {state}: the plan does not seek {subject.index}; its heaviest operators: {ran.heaviest()}",
            )
        if ran.holding(subject.forbids):
            wrong.append(
                f"{name}, {state}: the plan holds {ran.holding(subject.forbids)} — an operator it must not "
                f"({subject.forbids}); {ran.db_hits} db hits",
            )
        if _unasked_unions(subject.statement, ran):
            wrong.append(
                f"{name}, {state}: the plan holds {_unasked_unions(subject.statement, ran)} — a union the statement "
                f"does not ask for (no UNION in its text), a disjunction beside a seek read once per branch; "
                f"{ran.db_hits} db hits",
            )
        if subject.ceiling is not None and ran.db_hits > subject.ceiling:
            wrong.append(
                f"{name}, {state}: {ran.db_hits} db hits past the {subject.ceiling} its form allows — a cost that "
                f"grows faster than the project's lines; heaviest: {ran.heaviest()}",
            )
        if not ran.answer:
            wrong.append(
                f"{name}, {state}: answered no rows on its world — a plan judged on a statement that finds nothing "
                "is judged on work it never had to do; the world must hold what the statement looks for (KR-62)",
            )
        if subject.rows is not None and len(ran.answer) != subject.rows:
            wrong.append(f"{name}, {state}: answered {len(ran.answer)} rows, its world holds {subject.rows}")
        if subject.head_rows is not None and ran.rows_sought(subject.index) != subject.head_rows:
            wrong.append(
                f"{name}, {state}: its seek of {subject.index} found {ran.rows_sought(subject.index)} rows, its window "
                f"holds {subject.head_rows}",
            )
    if stale.db_hits > STALE_PLAN_COST * fresh.db_hits:
        wrong.append(
            f"{name} read the store {stale.db_hits} times on a plan made for an empty store against "
            f"{fresh.db_hits} after resampling — its plan follows the statistics; heaviest: {stale.heaviest()}",
        )
    if stale.answer != fresh.answer:
        wrong.append(f"{name} answered differently on the two plans")
    return wrong


def _judgement(name: str, subject: Subject, judged: list[Judged]) -> list[str]:
    """Every way ``name`` fails the gate over the forms the planner gave it, each form judged as the statement is
    and held to the statement's own answer. A red one names the forms, and where their tie is written down."""
    wrong: list[str] = []
    written = judged[0].stale
    for form in judged:
        said = name if len(judged) == 1 else f"{name} [{form.planned.spellings} of {SPELLINGS} spellings]"
        wrong += form.wrong
        if form.stale is None or form.fresh is None:
            continue
        _measured(said, form.stale, form.fresh)
        wrong += _what_is_wrong(said, replace(subject, index=form.planned.index), form.stale, form.fresh)
        if written is not None and form.stale.answer != written.answer:
            wrong.append(f"{said} answered differently from the statement as it is written")
    if wrong:
        wrong.append(
            f"{name} took {len(judged)} plan form(s) on the empty sample — "
            + "; ".join(str(form.planned) for form in judged) + f" ({TIE_ENTRY})",
        )
    return wrong


async def _judged_alone(repo: Neo4jRepository, driver: AsyncDriver, name: str, subject: Subject) -> list[str]:
    """What is wrong with ``subject`` on its own world, under ``name``."""

    async def world() -> dict[str, list[dict[str, Any]]]:
        return {name: await subject.build(repo)}

    judged = await _states(repo, driver, {name: subject}, subject.labels, world)
    return _judgement(name, subject, judged[name])


@pytest.mark.parametrize("name", [name for name in PINNED if name not in (*LINES_OF_A_PROJECT, *HEALTH_WINDOWS)])
async def test_a_pinned_statement_seeks_its_index_whatever_the_statistics_say(
    store: tuple[Neo4jRepository, AsyncDriver], name: str,
) -> None:
    repo, driver = store
    wrong = await _judged_alone(repo, driver, name, SUBJECTS[name])
    assert not wrong, "\n".join(wrong)


async def test_the_gate_names_the_statement_the_planner_tied_on(store: tuple[Neo4jRepository, AsyncDriver]) -> None:
    """The known answer (KR-59): `ITEMS_THAT_TIED` on the world of the statement that replaced it. Whichever plan
    the server gives the statement as written, some spelling takes the union of three seeks, and that form must be
    named for the rows it sought — a gate that passes it would pass the next statement that ties."""
    repo, driver = store
    subject = replace(SUBJECTS["requirement-coverage:items"], statement=ITEMS_THAT_TIED)
    wrong = await _judged_alone(repo, driver, "the statement that tied", subject)
    assert any(f"its window holds {subject.head_rows}" in line for line in wrong), (
        "the instrument went blind: the statement whose plan tied on an empty index sample passes the gate — "
        f"none of its {SPELLINGS} spellings was given the union of seeks, or the form was not run on the plan made "
        f"then ({TIE_ENTRY}); it said: {wrong}"
    )


async def test_the_gate_names_a_union_the_statement_did_not_ask_for(
    store: tuple[Neo4jRepository, AsyncDriver],
) -> None:
    """The second known answer (KR-62): `SPENT_THAT_TIED` on the world of the statement that replaced it. Its tie
    stands over the probes' seek, the second hint's variable, so only spellings that rename that one reach the union
    — and the union must be named: a gate that passes it judges the first hint's variable alone."""
    repo, driver = store
    subject = replace(SUBJECTS["claim-review-queue:spent"], statement=SPENT_THAT_TIED)
    wrong = await _judged_alone(repo, driver, "the statement that tied over its second seek", subject)
    assert any("a union the statement does not ask for" in line for line in wrong), (
        "the instrument went blind: the day's spending as it stood before KR-62 passes the gate — none of its "
        f"{SPELLINGS} spellings was given the union of the probes' seeks, or the union was not named ({TIE_ENTRY}, "
        f"section 17); it said: {wrong}"
    )


def test_the_judge_names_a_read_past_the_ceiling_its_form_allows() -> None:
    """The ceiling itself, on a known answer: the quadratic read it exists for takes minutes to run, and a
    read cut off by `READ_BOUND_S` is named for its time rather than its count."""
    name = "branches:list"
    subject = SUBJECTS[name]
    assert subject.ceiling is not None
    assert subject.rows is not None
    seek = f"NodeIndexSeek@neo4j RANGE INDEX {subject.index} WHERE project_id = $project_id AND name IS NOT NULL"
    answered = tuple(((("row", i),),) for i in range(subject.rows))

    def costing(hits: int) -> Ran:
        return replace(_plan_of((seek,)), db_hits=hits, answer=cast("Any", answered))

    assert not _what_is_wrong(name, subject, costing(subject.ceiling), costing(subject.ceiling))
    past = _what_is_wrong(name, subject, costing(subject.ceiling + 1), costing(subject.ceiling + 1))
    assert len(past) == 2 and all("grows faster than the project's lines" in line for line in past), past
    assert subject.ceiling < PROJECT_LINES * PROJECT_LINES, "the ceiling would pass a seek of every line per line"


class _Sampling(Neo4jRepository):
    """A store whose index samples are what a test says (KR-70): each index ``sampled`` holds a sample over that many
    rows — until it is resampled by force, where the store ``clears``, or for good. It answers only what the
    empty-sample arm reads and asks."""

    def __init__(self, sampled: dict[str, int], *, clears: bool) -> None:
        super().__init__(driver=None)
        #: Index name → (label, property, rows its sample was taken over); one more index sampled empty beside them.
        self.indexes = {name: (REQUEST_LABEL, f"p{i}", rows) for i, (name, rows) in enumerate({
            **sampled, "idx_sampled_empty": 0,
        }.items())}
        self.clears = clears
        self.resampled: list[str] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:  # noqa: ANN401 — Cypher params are dynamic
        if "GRAPH COUNTS" in cypher:
            return [{"data": {"indexes": [
                {"labels": [label], "properties": [prop], "indexType": "RANGE", "totalSize": rows}
                for label, prop, rows in self.indexes.values()
            ]}}]
        if "SHOW INDEXES" in cypher:
            return [
                {"name": name, "labelsOrTypes": [label], "properties": [prop], "type": "RANGE"}
                for name, (label, prop, _) in self.indexes.items()
            ]
        if "db.resampleIndex" in cypher:
            self.resampled.append(params["name"])
            if self.clears:
                label, prop, _ = self.indexes[params["name"]]
                self.indexes[params["name"]] = (label, prop, 0)
            return []
        raise AssertionError(f"the empty-sample arm asked the store what this double does not answer: {cypher}")


async def test_a_sample_left_over_rows_is_resampled_by_force_and_the_rescue_said() -> None:
    """(i) of KR-70: a wiped store whose index still holds a sample over rows — the arm resamples that index by force,
    the sample empties, the gate goes on, and the rescued refusal is a line a run shows."""
    store = _Sampling({"idx_claim_review_request_status": 2584}, clears=True)
    with pytest.warns(RescuedRefusal, match=r"ClaimReviewRequest.*2584") as said:
        sample = await _an_empty_sample(store, within=1.0, poll=0.01)
    assert sample.left == [], f"the arm refused although the sample emptied: {sample}"
    assert store.resampled == ["idx_claim_review_request_status"], (
        f"the arm resampled {store.resampled}, not the one index sampled over rows"
    )
    assert len(said) == 1 and re.search(r"\d+\.\d s", str(said[0].message)), (
        "the rescue does not say how long it took"
    )


async def test_a_sample_that_stays_over_rows_is_still_the_refusal() -> None:
    """(ii) of KR-70: the forced resampling does not empty the sample within the limit — the refusal stands, with its
    old words and what was done."""
    store = _Sampling({"idx_claim_review_request_status": 2584}, clears=False)
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        sample = await _an_empty_sample(store, within=0.05, poll=0.01)
    assert sample.left == ["['ClaimReviewRequest']['p0']: 2584"], f"the arm passed a sample over rows: {sample}"
    assert store.resampled == ["idx_claim_review_request_status"], "the arm refused without resampling first"
    assert "by force" in sample.done and "still sampled over rows" in sample.done, sample.done
    assert not [w for w in said if issubclass(w.category, RescuedRefusal)], "a refusal was said as a rescue"


async def test_an_empty_sample_is_neither_resampled_nor_said() -> None:
    """(iii) of KR-70: the sample is empty at once — nothing is resampled and no line is left."""
    store = _Sampling({}, clears=True)
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        sample = await _an_empty_sample(store, within=1.0, poll=0.01)
    assert sample.left == [] and sample.done == "", sample
    assert store.resampled == [], f"an empty sample was resampled: {store.resampled}"
    assert not said, [str(w.message) for w in said]


#: `claim-reviews:raise` as the gate planned it on 2026-11-24 (defect `aae10acd`), cut to the operators around the
#: `CacheProperties` that moved — the place the planner gave it on the empty sample.
RAISE_PLANNED = (
    "ProduceResults@neo4j raised",
    "Foreach@neo4j ",
    "CacheProperties@neo4j old.status",
    "Eager@neo4j ",
    "Apply@neo4j ",
    "Projection@neo4j old",
    "Foreach@neo4j ",
    "NodeIndexSeek@neo4j RANGE INDEX old:ClaimReviewRequest(project_id, entry_fqn) WHERE project_id = $pid",
)
#: The plan that ran under `HELD_PLAN` in that run: the same operators, its `CacheProperties` over the projection.
RAISE_RAN = (
    "ProduceResults@neo4j raised",
    "Foreach@neo4j ",
    "Eager@neo4j ",
    "Apply@neo4j ",
    "Projection@neo4j old",
    "CacheProperties@neo4j old.status",
    "Foreach@neo4j ",
    "NodeIndexSeek@neo4j RANGE INDEX old:ClaimReviewRequest(project_id, entry_fqn) WHERE project_id = $pid",
)


def _planned_as(lines: tuple[str, ...]) -> Planned:
    return Planned(_form(lines), "", "old:ClaimReviewRequest(project_id, entry_fqn)")


def test_a_cache_the_planner_placed_elsewhere_is_said_not_red() -> None:
    """(iv) of KR-70: the plan that ran differs from the one planned on the empty sample only in where its
    `CacheProperties` stands — not red, and the line names the subject and both places."""
    with pytest.warns(CachedElsewhere, match=r"claim-reviews:raise.*#2.*#5") as said:
        wrong = _ran_another_plan("claim-reviews:raise", _planned_as(RAISE_PLANNED), _plan_of(RAISE_RAN))
    assert wrong == [], wrong
    assert len(said) == 1, [str(w.message) for w in said]
    fewer = tuple(line for line in RAISE_RAN if not line.startswith("CacheProperties"))
    with pytest.warns(CachedElsewhere):
        assert _ran_another_plan("claim-reviews:raise", _planned_as(RAISE_PLANNED), _plan_of(fewer)) == [], (
            "a plan with one CacheProperties fewer is red"
        )


@pytest.mark.parametrize(("other", "ran"), [
    ("another seek", tuple(
        line.replace("(project_id, entry_fqn) WHERE", "(project_id, status) WHERE") for line in RAISE_PLANNED
    )),
    ("another operator", (*RAISE_PLANNED[:5], "Filter@neo4j old.status = $pending", *RAISE_PLANNED[5:])),
    ("another operator beside a moved cache", (*RAISE_RAN[:5], "Filter@neo4j old.status = $pending", *RAISE_RAN[5:])),
])
def test_a_plan_that_differs_past_its_caches_is_red(other: str, ran: tuple[str, ...]) -> None:
    """(v) of KR-70: what ran differs by a seek or by any operator but `CacheProperties` — red, as before."""
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        wrong = _ran_another_plan("claim-reviews:raise", _planned_as(RAISE_PLANNED), _plan_of(ran))
    assert len(wrong) == 1 and "ran another one" in wrong[0], f"{other} passed: {wrong}"
    assert not said, f"{other} was said as a moved cache: {[str(w.message) for w in said]}"


def test_the_plan_that_was_planned_is_neither_red_nor_said() -> None:
    """(vi) of KR-70: the plan that ran is the one planned."""
    with warnings.catch_warnings(record=True) as said:
        warnings.simplefilter("always")
        wrong = _ran_another_plan("claim-reviews:raise", _planned_as(RAISE_PLANNED), _plan_of(RAISE_PLANNED))
    assert wrong == [] and not said, (wrong, [str(w.message) for w in said])


async def _judged_read(
    driver: AsyncDriver, name: str, subject: Subject, *, options: str, bound: float,
) -> tuple[Ran | None, list[str]]:
    """One read in the state the statistics are in: its plan first, and a plan holding what it must not is named
    without the read being run; then the read itself, stopped after ``bound`` seconds."""
    planned = await _explained(driver, subject.statement, subject.on_empty[0], options=options)
    held = _plan_of(tuple(plan_operators(planned))).holding(subject.forbids)
    if held:
        return None, [f"{name}: the plan holds {held} — an operator it must not ({subject.forbids}); not run"]
    try:
        return await _ran(driver, subject.statement, subject.on_empty, timeout=bound, options=options), []
    except Neo4jError as exc:
        return None, [f"{name}: stopped after {bound} s, past what a read linear in the lines takes: {exc.code}"]


async def test_every_read_of_a_project_s_lines_seeks_its_index_whatever_the_statistics_say(
    store: tuple[Neo4jRepository, AsyncDriver],
) -> None:
    """The reads of KR-31, on one world: each planned on the empty store, the world built once, then each in
    both states of the statistics. Their world takes a minute, and it is the same one."""
    repo, driver = store
    subjects = {name: SUBJECTS[name] for name in LINES_OF_A_PROJECT}

    async def world() -> dict[str, list[dict[str, Any]]]:
        await _lines_of_a_project_world(repo)
        return {name: subject.on_empty for name, subject in subjects.items()}

    labels = (ENTRY_LABEL, *BRANCH_WRITES, "KnowledgeReviewState")
    judged = await _states(repo, driver, subjects, labels, world, bound=READ_BOUND_S)
    wrong = [line for name, subject in subjects.items() for line in _judgement(name, subject, judged[name])]
    completing = judged["anchors:complete-with-tips"][0].stale
    if completing is not None and dict(completing.answer[0])["completed"] != PENDING_ANCHORS:
        wrong.append(f"the world's {PENDING_ANCHORS} pending anchors were not what was completed: {completing.answer}")
    listing = judged["claim-measuring:pending"][0].stale
    if listing is not None and dict(listing.answer[0])["total"] != UNCOMPARED_POSITIONS:
        wrong.append(
            f"the completion listed {dict(listing.answer[0])['total']} positions of the project; its lines hold "
            f"{UNCOMPARED_POSITIONS}",
        )
    assert not wrong, "\n".join(wrong)


async def test_every_window_of_the_health_read_seeks_its_index_whatever_the_statistics_say(
    store: tuple[Neo4jRepository, AsyncDriver],
) -> None:
    """The health read's windows (KR-40), on one world: a week of an installation and ten times its history behind
    it. Each is asked with the parameters the health read gives it, planned on the empty store, then judged in both
    states of the statistics — and its seek must find the rows of its window, not of the history."""
    repo, driver = store
    asked = await _health_asks()
    subjects = {name: replace(SUBJECTS[name], on_empty=[asked[name][1]]) for name in HEALTH_WINDOWS}
    wrong = [
        f"{name}: the health read runs another statement under this name" for name, subject in subjects.items()
        if asked[name][0] != subject.statement
    ]

    async def world() -> dict[str, list[dict[str, Any]]]:
        await lay_down_the_week(repo)
        await lay_down_the_history(repo)
        return {name: subject.on_empty for name, subject in subjects.items()}

    labels = (PROBE_LABEL, DELTA_LABEL, COMPARISON_LABEL, "KnowledgeReviewState")
    judged = await _states(repo, driver, subjects, labels, world)
    for name, subject in subjects.items():
        wrong += _judgement(name, subject, judged[name])
    assert not wrong, "\n".join(wrong)


async def test_a_line_reads_the_base_of_its_own_repository_and_none_where_it_has_none(
    store: tuple[Neo4jRepository, AsyncDriver],
) -> None:
    """The base is read once for the project now, and handed to each line by its repository: what the two
    reads answered before (KR-31) — and another project holding the same names is nobody's base."""
    repo, _ = store
    rootless = "aaaaaaaa-0000-0000-0000-000000000000"
    sides = ((PID, REPO, "main"), *((PID, *sibling) for sibling in SIBLING_REPOS), (OTHER_PID, OTHER_REPO, "main"))
    for project, repo_id, base in sides:
        tip = f"{project[:4]}-{base}"
        stats = await sync_branches(repo, project_id=project, repo_id=repo_id, branches=[
            BranchSpec(name=base, tip_sha=tip, is_default=True, is_base=True, parent_inferred=False),
            BranchSpec(name=SIBLING_LINE, tip_sha=f"{repo_id[:4]}-line", parent=base),
        ], merges=[])
        assert not stats.refused, stats.refused
    stats = await sync_branches(repo, project_id=PID, repo_id=rootless, branches=[
        BranchSpec(name=SIBLING_LINE, tip_sha="rootless-line", parent_inferred=False),
    ], merges=[])
    assert not stats.refused, stats.refused
    theirs = {
        (REPO, "main"): ("main", f"{PID[:4]}-main"), (REPO, SIBLING_LINE): ("main", f"{PID[:4]}-main"),
        (rootless, SIBLING_LINE): (None, None),
    }
    for repo_id, base in SIBLING_REPOS:
        theirs[(repo_id, base)] = theirs[(repo_id, SIBLING_LINE)] = (base, f"{PID[:4]}-{base}")

    def bases(rows: list[dict[str, Any]]) -> dict[tuple[str, str], tuple[str | None, str | None]]:
        assert len({(row["repo_id"], row["name"]) for row in rows}) == len(rows), f"a line answered twice: {rows}"
        assert [(row["repo_id"], row["name"]) for row in rows] == sorted((row["repo_id"], row["name"]) for row in rows)
        return {(row["repo_id"], row["name"]): (row["live_base_branch"], row["live_base_tip"]) for row in rows}

    assert bases(await repo.query(LIST_BRANCHES, project_id=PID)) == theirs
    overlays = {
        "repo_id": "", "project_id": PID, "deleted": BRANCH_STATUS_DELETED, "active": BRANCH_STATUS_ACTIVE,
    }
    lines = {key: value for key, value in theirs.items() if key[1] == SIBLING_LINE}
    assert bases(await repo.query(STALE_OVERLAYS, **overlays)) == lines, "the base line is not a line to refresh"
    one_repo = {key: value for key, value in lines.items() if key[0] == REPO}
    assert bases(await repo.query(STALE_OVERLAYS, **{**overlays, "repo_id": REPO})) == one_repo
