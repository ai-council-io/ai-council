"""Application-level time budgets for one-shot ops dispatched to VM agents.

A «one-shot agent op» (commit-message draft, commit, pre-commit check,
push, diff fetch) travels a multi-layer chain, and EVERY layer is
tempted to carry its own timeout:

    browser → nginx (proxy_read_timeout) → api-gateway (rag stub call)
    → rag-service (DispatchToAgentRequest.timeout_seconds)
    → agent-gateway (asyncio.wait_for) → VM agent handler

The incident these constants exist because of (2026-08-06, «Generate
Message» click on task 50952b78): the LLM draft over a 92 KB diff
legitimately needed more than 60 s, but three layers carried their own
unaligned 60 s caps — nginx ``proxy_read_timeout 60s``, the rag-service
dispatch budget 60 s, and the SAME 60 s reused as the transport
deadline. The browser saw a bare 504 while the LLM was still working.

The alignment rule
------------------

There is exactly ONE application budget per op — the constants below.
The budget rides the wire as ``DispatchToAgentRequest.timeout_seconds``
and bounds the agent-gateway ``wait_for``. Every OTHER layer derives
from it instead of inventing its own number:

* transport deadline on the call that carries the budget:
  ``deadline_for_budget(budget)`` (budget + margin, never below the
  generic default) so the SERVER's clock always fires first and the
  caller receives the server's specific error instead of a bare
  ``DEADLINE_EXCEEDED``;
* api-gateway's per-call timeout on the rag-service RPC that wraps the
  dispatch: the same ``deadline_for_budget(budget)``;
* nginx scoped location ``proxy_read_timeout``: above the derived
  transport deadline (see the ``/api/v1/tasks/…`` nested location in
  ``ui/nginx-server-common.conf``).

When adding a new one-shot agent op, add its budget HERE and align all
three derived layers on it. Do not hardcode timeouts at the call sites.
"""
from __future__ import annotations

import math
from typing import Final

from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS

# One-shot LLM draft of a commit message over the task's working-tree
# diff. Real diffs reach 100 KB+ and the draft legitimately takes
# minutes (incident 2026-08-06: >60 s on a 92 KB diff, killed at 60 s).
# The click is synchronous, so the budget also caps how long the UI
# waits — 300 s is the ceiling for a one-click action, and a genuine
# hang is indistinguishable from a slow draft past it anyway.
SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS: Final[int] = 300

# ``git add`` + ``git commit`` on the stand — GPG signing and
# pre-commit hooks can stretch wall time well past a «fast git op».
COMMIT_BUDGET_SECONDS: Final[int] = 120

# Operator-resolved pre-commit command (lint / test suite) run on the
# stand via ``sh -c``. Test suites are the long pole.
PRECOMMIT_CHECK_BUDGET_SECONDS: Final[int] = 360

# ``git push`` to the forge remote.
PUSH_BUDGET_SECONDS: Final[int] = 120

# Working-tree diff fetch dispatched directly to the agent
# (``dispatch_get_diff`` legacy path). ``git diff`` is fast; the budget
# is a generous cap, not an expectation. The cached
# ``dispatch_get_diff_via_workspace`` path derives its own transport
# deadline from the same value.
GET_DIFF_BUDGET_SECONDS: Final[int] = 60

# One-shot LLM draft of a git branch name from the operator's task title
# (New Task dialog «suggest» button). Unlike the ops above this one does
# NOT travel to a developer VM — the orchestrator dispatches it to the
# host ``agent-job-worker`` — but it is the same shape: a synchronous
# click that waits on a one-shot generation, so it obeys the same
# alignment rule. A branch name is a handful of tokens; the value is a
# generous cap, and it must stay above nothing else (it is the innermost
# clock: the activity's own wall-clock allowance, the workflow's
# start_to_close, and the route's transport deadline all derive from it).
SUGGEST_BRANCH_NAME_BUDGET_SECONDS: Final[int] = 60

# «Check now» on System health (RN-1.0): one no-tools ``claude -p`` on the host
# ``agent-job-worker``, plus ``claude --version``. The same synchronous shape as
# the branch-name draft and the same alignment rule — the activity's own cap,
# the workflow's start_to_close, the RPC's wait and the route's transport
# deadline all derive from this one number. Not below the out-of-band pickup
# bound (60 s): a check nobody picks up must be answered by the workflow's
# sentence naming the worker, not by the RPC's own clock.
CONNECTION_CHECK_BUDGET_SECONDS: Final[int] = 60

# Reading the model names the host's Claude CLI is configured with: a file read on
# the host worker, not a model call. One constant for both layers the number
# bounds — the activity's `start_to_close_timeout` and review-service's wait for
# the workflow that runs it. A `settings.json` read that takes longer than this is
# not slow, it is stuck.
READ_CLAUDE_MODELS_BUDGET_SECONDS: Final[int] = 10

# How many units ONE sighted review call may carry. The sighted reviewer stands in a
# checkout with read-only tools and the project graph, and it explores the tree for
# every unit it is given — so its time grows with the units, where the blind
# reviewer's single pass over a prompt does not. Measured 2026-09-23 on the host
# worker, sighted, 55-57 rules, 168 000-181 000 prompt characters:
#
#     one unit     167.0 s over 7 turns, 239 s, 294.4 s over 11 turns
#     two units    timed out at 299 s with an empty reply (the old 300 s budget)
#
#     probe: grep -E "run_review_group: [0-9]+ unit|agent_runner: claude (took|timed out)" \
#            /tmp/ajw.log          (the worker logs both since 2026-09-23)
#
# Two, not one: a unit's neighbours in the same directory are judged in the same
# call, which is what the grouping is for, and two is the largest call the budget
# below covers with room. The blind posture keeps `MAX_UNITS_PER_CALL`
# (review-service `grouping`), a bound on prompt size rather than on exploration.
#
# A TRANSPORT number, not an identity: the pieces of a group keep its anchor, so
# moving this re-reviews nothing (`split_for_transport`). It and the budget below are
# one measurement and move together.
REVIEW_UNITS_PER_SIGHTED_CALL: Final[int] = 2

# One review CALL — one ``claude -p`` pass over at most `REVIEW_UNITS_PER_SIGHTED_CALL`
# sighted units (or `MAX_UNITS_PER_CALL` blind ones), the correction included.
#
# Nobody waits on it: a review run is resumable by construction, so an exhausted
# budget costs the units of THIS call, which come back as pending on the next run.
# But a budget below what the reviewer needs is not a slower convergence either —
# the same units time out on every run and never converge. That is what 300 s did.
#
# Why 1200 s. The 300 s it replaces was chosen for a blind pass and justified by "the
# ask is bounded by MAX_UNITS_PER_CALL units" — a bound nothing enforced until
# 2026-09-23, because `split_for_transport` had no caller. Against the measurement
# above, 1200 s is four times the slowest single sighted unit (294.4 s) and leaves a
# two-unit call about twice that each, which the live run after this change measures.
# A blind pass took 17-157 s on the release gate's one-file diff, so the number is the
# sighted posture's.
#
# FOUR layers derive from it, and none restates it:
#
#     activity run cap        = this number      agent_job_worker/activities/review
#     workflow start_to_close = total + 30       workflows/review_groups
#     whole-run ceiling       = review_run_budget_seconds()   below, by waves
#     the MCP poll            = review_poll_ceiling_seconds() below
#
# The comment here once read "the dispatching workflow does not exist yet ... No RPC
# carries this op, so there is no transport deadline either". Both halves expired —
# the workflow was built, then `RunReview` carried the op, then every review road
# stopped waiting and the poll took that layer over — and nobody had to notice for the
# alignment to hold, because each layer derives rather than restates. That is the
# whole reason this constant exists.
REVIEW_GROUP_BUDGET_SECONDS: Final[int] = 1200

# One knowledge-review RUN (ADR-195, KC-2.4): one ``claude -p`` pass over the entries of one
# line, standing in that line's checkout with read-only tools, the correction included.
#
# NOT measured for this job: the substrate's throughput is KC-2.0's open question. Taken from
# the one measured sighted posture there is — the code reviewer's, above, whose slowest single
# unit took 294.4 s exploring a tree — because a knowledge reviewer explores the same way: it
# reads the code an entry speaks of and follows it. Nobody waits on a run; an exhausted budget
# returns its entries to the queue, which counts it as a failed attempt.
KNOWLEDGE_REVIEW_BUDGET_SECONDS: Final[int] = REVIEW_GROUP_BUDGET_SECONDS

# The SHORT CALL that now opens every knowledge review (KR-8): one `claude -p` with no tools and no
# MCP over the material the worker assembled — the entry, the diff and the bodies of the symbols the
# position was checked on.
#
# The first live window, 2026-10-21 on the dev stand, REFUTED the estimate this number was first
# built on. The 2026-10-18 probe (`knowledge/note/af32cd999be9447ea576ee94f28b6790`) read the short
# call as costing "seconds of wall clock, because there is nothing to explore", and 240 s was that
# estimate times ten. What the worker's own log actually measured:
#
#     short: 2 tasks   60.1 s   $0.2484
#     short: 4 tasks   98.1 s   $0.3559
#     short: 4 tasks  221.0 s   $0.5806   (3 turns, then rejected on its grounds)
#
# So 240 s was never a factor of ten — on the slowest of three calls it was 1.09, and the 19 s left
# could not repeat a 221 s attempt the verbatim-grounds rule (R-KR-16) had just rejected. The budget
# holds ONE measured attempt and ONE correction of the same size: 2 x 221 rounded up. A call nobody
# waits on gains nothing by being tight, and losing the correction costs the whole point of the
# tier — the tasks are handed to the agent, at roughly six times the price per task.
KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS: Final[int] = 480

# One knowledge-review RUN now spends BOTH tiers in one activity: the short call over every task,
# then the agent over the code tasks the short call escalated. The activity's cap is their SUM by
# construction — not a third literal, because the shortest cap in a path wins silently and two
# numbers for one allowance drift (ADR-115, the convention on budgeted calls). The orchestrator's
# `start_to_close` for `run_knowledge_review` is derived from THIS, and
# `tests/unit/test_contracts/test_the_review_budget_has_one_source_across_four_layers.py` asserts
# the identity rather than the arithmetic.
KNOWLEDGE_REVIEW_RUN_SECONDS: Final[int] = (
    KNOWLEDGE_REVIEW_SHORT_CALL_SECONDS + KNOWLEDGE_REVIEW_BUDGET_SECONDS
)

# Entries one run carries. Four, against the code reviewer's two sighted units per call: an
# entry is one claim to check, where a unit is a file of changes judged against a rulebook. A
# TRANSPORT number like `REVIEW_UNITS_PER_SIGHTED_CALL` — it moves with the budget above, and
# KC-2.0's measurement is what should move both.
KNOWLEDGE_REVIEW_ENTRIES_PER_RUN: Final[int] = 4

# What the review activity spends BEFORE the model call, reading the group's own
# few files out of the checkout it stands in (block 5.M.2.g).
#
# DERIVED from the git call's own cap rather than chosen: `diff_hunks` bounds
# itself with `GIT_TIMEOUT_SECONDS`, so a second literal here would be a second
# cap on one operation, and the shorter one wins silently with an error naming the
# wrong layer. That is the exact shape `REVIEW_GROUP_BUDGET_SECONDS` above records
# having paid for twice.
#
# It is a real addend and not a rounding: the model budget starts AFTER the read,
# so a group whose repository is locked by another process can spend the whole git
# allowance and still be entitled to its full pass.
REVIEW_MATERIAL_READ_SECONDS: Final[int] = int(GIT_TIMEOUT_SECONDS)

# What one group costs END TO END — the number every outer layer derives from.
#
# The activity's two clocks are consecutive, not nested: `run_agent` gets
# `REVIEW_GROUP_BUDGET_SECONDS` for itself, and the material read happens before it
# starts. A `start_to_close` derived from the model budget alone would cut a healthy
# pass whose read was slow, and Temporal would report the timeout as the activity's
# — the failure this module's own history is written about.
REVIEW_GROUP_TOTAL_SECONDS: Final[int] = (
    REVIEW_GROUP_BUDGET_SECONDS + REVIEW_MATERIAL_READ_SECONDS
)

# One SECOND PASS over a whole run's findings — block B6's model half. ONE call
# per run rather than one per group, and the budget follows that shape: ground B
# is "a line of this change refutes the claim", and the refuting line is often in
# a different file from the finding, so a per-group split would hide the very
# evidence the pass exists to find.
#
# Nobody waits on it, and its failure mode is the mildest in this module: an
# exhausted budget means the pass reports NOT_PERFORMED with a cause, every
# finding stands, and the run may be published only with a person confirming each
# comment. That is exactly the outcome of having no judge at all — this pass can
# only ever REMOVE comments, so running out of time costs noise, never a defect.
#
# Why 300 s, and NOT derived from the group budget: the ask is a different SHAPE (all
# findings, whole diff, once, blind — no tools, no tree), so a derivation would encode
# a relationship that does not exist. The two used to be equal, and that equality was
# never a reason: when the sighted group budget rose to 1200 s (2026-09-23) this pass
# stayed where its own measurement puts it — 7 s, 13 s and 36.2 s over 3-5 comments
# and up to 40 901 characters of diff (`grep "run_second_pass\|claude took" /tmp/ajw.log`),
# so 300 s is eight times the slowest pass seen.
#
# Two layers derive from it, and there is no third: the activity's own run cap and
# the dispatching workflow's start_to_close. No RPC carries this op, so there is
# no transport deadline — and that sentence is the one this module has watched
# expire once already (see REVIEW_GROUP_BUDGET_SECONDS above), so read it as true
# today rather than as a property.
SECOND_PASS_BUDGET_SECONDS: Final[int] = 300

#: How many review calls `ReviewGroupsWorkflow` has in flight at once. Defined HERE
#: and imported by the workflow, which slices its dispatch loop by it, so the ceiling
#: below counts the very waves the workflow runs — one number, not a number and its
#: restatement. (Shared cannot import the orchestrator; the other direction is open,
#: and the workflow already takes its group budget from this module.)
#:
#: It is part of that workflow's COMMAND SEQUENCE, not a tuning knob: it decides how
#: many activities are scheduled before each await, so a new value stops every run
#: recorded under the old one from replaying (see the workflow's module docstring).
#: What the workflow actually schedules per wave is pinned against its history by
#: `test_a_review_group_failure_is_not_a_dead_run.py`.
#:
#: The ceiling used to charge every call in sequence instead, "deliberately generous
#: instead of exact". The generosity was not free: it masked the missing prologue for
#: years (it absorbed it from about five calls up), and once a sighted call needed
#: more than ~574 s it pushed `review_run_budget_seconds(2000)` — the review-material
#: sweep's floor — past the shipped 14-day max age.
REVIEW_CALLS_IN_FLIGHT: Final[int] = 16

#: What one WAVE spends besides its calls' own clock, restated from the orchestrator
#: because its parts are the workflow's own activity options: the wave's
#: reviewer-token mint (30 s x 3 attempts + 3 s backoff = 93), the out-of-band pickup
#: bound a host dispatch waits under (60), and Temporal's margin above the call
#: (`start_to_close` = total + 30).
#: 183, rounded up. The same gate derives the true figure from the workflow's own
#: dispatches and fails when this stops covering it.
REVIEW_WAVE_OVERHEAD_SECONDS: Final[int] = 200

#: Everything one wave can spend: the slowest call in it (the calls run together), and
#: the wave's own overhead.
REVIEW_WAVE_ALLOWANCE_SECONDS: Final[int] = (
    REVIEW_GROUP_TOTAL_SECONDS + REVIEW_WAVE_OVERHEAD_SECONDS
)

#: What the run spends outside its prologue and its waves: workflow tasks and the
#: hand-off between them. Small, and a liveness bound, so rounding up is safe.
REVIEW_RUN_MARGIN_SECONDS: Final[int] = 60

#: What one DISPATCH spends before its first group goes out.
#:
#: `ReviewGroupsWorkflow` stages the project's rule bodies, resolves the project's
#: identity, materialises the review clone, writes the reviewer's checkout out of it
#: and mints the reviewer's token. Worst case, derived from the orchestrator's own
#: constants::
#:
#:     stage_review_rules         90 x 3 = 270   (2026-09-26, ADR-169: rules
#:                                               travel by name, their bodies are
#:                                               staged once per dispatch)
#:     resolve_review_identity    30 x 3 =  90
#:     resolve_review_bases      330 x 3 = 990
#:     stand_up_review_checkout  210 x 2 = 420   (2026-09-22: the tree the
#:                                               sighted reviewer stands in)
#:     mint_ingest_token          30 x 3 =  90
#:     retry backoff (1 s + 2 s per three-attempt activity, 1 s for the checkout) 13
#:                                        ----
#:                                        1873
#:
#: Rounded up, because over-estimating a liveness bound is the safe direction and
#: the exact figure would then be a fifth cap to keep aligned. Since ADR-169 a run is
#: one dispatch per wave and each dispatch pays its own prologue; after the first,
#: the clone already holds both ends and the checkout already stands, so the steps
#: are cheap — but a ceiling is a bound, and a bound is the worst case.
#:
#: **This is a restatement, and it is the only honest shape available.** The three
#: budgets live in the orchestrator; shared cannot import a service, and neither
#: of this ceiling's two readers — review-service and api-gateway — may import the
#: orchestrator either. So the guarantee cannot travel with the creating code
#: (option 1 of `correctness-must-not-depend-on-a-hand-maintained-registry`) and
#: takes option 2 instead: `test_the_review_ceiling_covers_the_prologue.py` reads
#: those constants from the orchestrator and fails when this number stops covering
#: them. Raising any prologue budget therefore breaks the build rather than the
#: run.
REVIEW_PROLOGUE_BUDGET_SECONDS: Final[int] = 1900


def review_run_budget_seconds(calls: int) -> float:
    """Ceiling on a WHOLE review run that makes ``calls`` model calls.

    A LIVENESS bound, not a scheduling decision: cutting a run that is still
    producing answers would throw away work about to be stored.

    **Counted in WAVES.** The workflow runs `REVIEW_CALLS_IN_FLIGHT` calls at a time
    and each wave ends with its slowest call, so the group phase costs one
    `REVIEW_WAVE_ALLOWANCE_SECONDS` per wave, not one call budget per call. It charged
    every call in sequence until 2026-09-23 — generous by up to the wave size, which
    is what hid the missing prologue below and what made the sweep floor built on this
    function outgrow its 14-day default the moment the per-call budget rose.

    This used to continue "the workflow already bounds each group
    (`start_to_close`) and each pickup (`schedule_to_start`), so anything this
    catches is the workflow itself being unreachable." Both halves of that
    enumeration were true and the CONCLUSION drawn from them was false: the
    workflow's PROLOGUE — identity, materialisation, mint, each retried three
    times — is neither a group nor a pickup, and it was in no addend. A review of
    four directories or fewer whose fetch met a transient blip and used its
    attempts was cut by this ceiling while the workflow was healthy and doing
    exactly what it was asked, and the caller reported "could not reach the
    model". That is the shape the budget convention names: the shortest cap wins,
    silently, and the error names the transport instead of the cause.

    The correction is kept rather than overwritten because the sentence was not
    wrong about what it listed — it was wrong about the list being complete, and a
    reader who checks only the named layers will agree with it again.

    Larger runs hid it: calls run in waves, so the old per-call term was generous
    by a factor of `calls / ceil(calls / wave)` and absorbed the prologue from about
    five calls up. That masking was an accident of an unrelated over-estimate, not a
    bound — which is why the prologue is its own addend, and why the waves are now
    counted exactly rather than over-estimated.

    Lives here rather than in review-service because callers in THREE services need
    it — the judge that awaits the workflow, the MCP tool that polls the run, and the
    review-material sweep whose floor it is. A copy on any side would be the second
    cap this module exists to prevent.

    ``calls`` may be an UPPER BOUND rather than the exact count: a caller that holds
    only the file list can pass it, because a call carries one or more files and
    therefore calls never outnumber files. Over-estimating lengthens a liveness
    timeout, which is the safe direction.

    **Counted in DISPATCHES since ADR-169.** A run is one `ReviewGroupsWorkflow`
    execution per wave — one execution carried a whole run until 2026-09-25, when 199
    calls went out in one 12.9 MB start and Temporal refused it at its 4 MiB frontend —
    and every dispatch pays its own prologue and its own margin. So a run of ``calls``
    costs ``ceil(calls / REVIEW_CALLS_IN_FLIGHT)`` dispatches, and one dispatch of up to
    a wave of calls costs exactly ``review_run_budget_seconds(its calls)``: the judge
    waits each dispatch out under this same function, and the waits add up to the run's
    ceiling with nothing left over and nothing missing.
    """
    dispatches = math.ceil(max(calls, 1) / REVIEW_CALLS_IN_FLIGHT)
    return dispatches * (
        REVIEW_PROLOGUE_BUDGET_SECONDS
        + REVIEW_WAVE_ALLOWANCE_SECONDS
        + REVIEW_RUN_MARGIN_SECONDS
    )


#: How long the reverse proxy in front of the MCP endpoint will hold ONE request
#: open: `proxy_read_timeout` inside `location = /mcp` in
#: `ui/nginx-server-common.conf`, which names this constant back.
#:
#: This is not a budget anybody chose for review — it is somebody else's ceiling,
#: recorded here so the poller can stay under it. Raising one without the other
#: re-opens the crossing described on `review_poll_ceiling_seconds`.
#:
#: **Read it as nginx defines it, which is NOT "how long a request may take".**
#: `proxy_read_timeout` bounds the gap between two successive reads from the
#: upstream, so a server that emits anything periodically resets it and is never
#: cut. That makes this constant load-bearing only while our MCP transport stays
#: SILENT for the duration of a tool call — so that was measured rather than
#: assumed (2026-09-10, raised by the peer session `ai-council-2d`):
#:
#:     grep -c '_SSE_PING_INTERVAL|move_on_after'  mcp/server/streamable_http.py         -> 0
#:     the same, control:                          mcp/server/_streamable_http_modern.py -> 4
#:     the RUNNING server, POST initialize:        mcp-session-id: 6b9ccf53…             -> legacy
#:
#: The keepalive ping exists ONLY in the modern transport, which serves protocol
#: 2026-07-28 and by construction has no session ids. Ours issues one, so it is
#: on the legacy path, which has no periodic emitter at all: between the response
#: headers and the result event there is nothing to read, and the gap is the whole
#: tool call. **If this deployment ever moves to the session-less modern
#: transport, that ping resets the timer every 15s and this cap stops being
#: needed** — check the transport before keeping it.
MCP_REQUEST_ALLOWANCE_SECONDS: Final[int] = 3600

#: What the poller keeps back so its OWN answer wins the race against the proxy.
#:
#: Enough for the last read plus rendering the reply: a poll that expired at the
#: exact allowance would be cut mid-sentence, which is the failure it exists to
#: replace.
MCP_COLLECT_MARGIN_SECONDS: Final[int] = 120


def review_poll_ceiling_seconds(calls: int, *, spent_seconds: float = 0.0) -> float:
    """How long an MCP tool may poll a dispatched review INSIDE one tool call.

    ``spent_seconds`` is what the SAME tool call has already used before it started
    polling — the pre-commit review checks its base first, and that check may wait
    minutes (`gateway_client.BASES_READ_TIMEOUT_SECONDS`). The proxy counts the whole
    call, so the poll gets what is LEFT of the allowance; a call that has nothing left
    polls zero times and answers "STILL RUNNING" at once, which the next identical
    call collects.

    **What this does NOT do: it does not shorten the run.** The run is dispatched
    and keeps going at its own budget; this bounds only how long one tool call
    waits for it. When the ceiling is reached the tool answers "STILL RUNNING" and
    says to call again with the same patch, which re-attaches to the same run
    because a run is addressed by the CONTENT of the change. So a review too large
    to finish inside one call is collected by a second call, never lost.

    Why a cap at all: an agent's tool call reaches this server through a reverse
    proxy that holds a request open for `MCP_REQUEST_ALLOWANCE_SECONDS` and then
    cuts it. `review_run_budget_seconds` has NO upper bound — it grows with the
    diff — so past some size it asks to wait longer than the transport will allow,
    and the transport wins. That hands the agent a connection error where the tool
    had an honest sentence ready to send, which is the exact failure the dispatch
    shape was built to remove, one hop further out. Where that size is today is
    found by `test_the_agents_poll_fits_inside_the_proxy_allowance.py`, not written
    here: a crossing stated in prose went stale twice as the budgets moved.

    **The cost of this shape, stated because `min` hides it.** Above the crossing
    the ceiling is CONSTANT: a review past it and one a hundred times larger get the
    same wait, while the run budget they are capped from keeps growing. So the bigger
    the review, the
    likelier one call does not see it finish — and a reader who meets `min` here
    will naturally read it as "this is how long a review takes", which is the one
    thing it does not mean. It buys the honest sentence in exchange for a second
    call, and that trade is only acceptable because the second call is free: a run
    is addressed by the digest of its request, so an identical call re-attaches
    rather than paying for a second review. Named by the peer session
    `ai-council-2d`, who read the asymmetry off the shape before anyone hit it.

    Blind spots, both by construction:

    * The number here is the allowance of the SHIPPED configuration. A dev stand
      whose MCP bridge is registered straight at `localhost:8090` bypasses the
      proxy entirely, so on that stand this cap only ever makes the tool give up
      EARLIER than it had to — conservative, never wrong.
    * It is read from the checkout's nginx config, not from the config inside the
      running container, so an image built before a change to either side is not
      covered. Only a rebuild moves that.
    """
    return min(review_run_budget_seconds(calls), mcp_collect_ceiling_seconds(spent_seconds=spent_seconds))


def mcp_collect_ceiling_seconds(*, spent_seconds: float = 0.0) -> float:
    """How long ONE MCP tool call may wait on a dispatched run: the proxy's allowance, less the margin
    the tool needs to answer in its own words, less what the call has already spent.

    Every MCP tool that dispatches polls under this — the review through
    :func:`review_poll_ceiling_seconds`, the knowledge import directly (its work has no budget of
    its own to take the minimum with: it grows with the bundle). When the ceiling is reached the
    tool answers that the run is still going and that the same call re-attaches to it.
    """
    left = MCP_REQUEST_ALLOWANCE_SECONDS - MCP_COLLECT_MARGIN_SECONDS - spent_seconds
    return max(0.0, float(left))


#: How many attempts the orchestrator's material activities get.
#:
#: A RESTATEMENT of `MATERIAL_RETRY`, which lives in the orchestrator and cannot
#: be imported from shared — the same unavoidable shape as
#: `REVIEW_PROLOGUE_BUDGET_SECONDS`, and it takes the same option 2: the gate in
#: `test_the_review_ceiling_covers_the_prologue.py` derives the real policy from
#: the workflow and fails when this stops matching.
REVIEW_MATERIAL_ATTEMPTS: Final[int] = 3

#: What Temporal WAITS between those attempts: 1 s, then 2 s.
REVIEW_MATERIAL_BACKOFF_SECONDS: Final[int] = 3


def review_measure_budget_seconds() -> float:
    """Ceiling on ONE measurement workflow — the file list, or the hunks.

    A LIVENESS bound on `ReviewChangeWorkflow` and `ReviewHunksWorkflow`, awaited
    by review-service exactly the way `review_run_budget_seconds` bounds the
    judging run. Both measurements have the same shape — the shared prologue, then
    a single git activity under `MATERIAL_RETRY` — so they share one number rather
    than carrying one each: two constants for one shape drift, and the drift is
    invisible because each reads correctly on its own.

    Unlike the prologue term, the git term is DERIVED. `GIT_TIMEOUT_SECONDS` lives
    in this same package, so nothing has to remember it: raising the git bound
    raises this ceiling in the same edit. The ``+ 30`` mirrors what the activities
    give their own ``start_to_close_timeout`` — the inner bound must fire first, so
    the caller gets git's specific reason rather than a bare cancellation.

    Deliberately NOT `review_run_budget_seconds(1)`. That one carries a group
    budget and a wave margin, neither of which a measurement can spend, and
    borrowing it would mean a reader could not tell which cap a timeout came from.
    It is smaller as a result, which is the correct direction: a measurement that
    has not answered in this long is not slow, it is stuck.
    """
    return (
        REVIEW_PROLOGUE_BUDGET_SECONDS
        + (GIT_TIMEOUT_SECONDS + 30) * REVIEW_MATERIAL_ATTEMPTS
        + REVIEW_MATERIAL_BACKOFF_SECONDS
    )


def all_agent_op_budgets() -> dict[str, int]:
    """Every budget by name — drift-guard tests iterate this."""
    return {
        "suggest_commit_message": SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
        "commit": COMMIT_BUDGET_SECONDS,
        "precommit_check": PRECOMMIT_CHECK_BUDGET_SECONDS,
        "push": PUSH_BUDGET_SECONDS,
        "get_diff": GET_DIFF_BUDGET_SECONDS,
        "suggest_branch_name": SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
        "connection_check": CONNECTION_CHECK_BUDGET_SECONDS,
        "review_group": REVIEW_GROUP_BUDGET_SECONDS,
        "second_pass": SECOND_PASS_BUDGET_SECONDS,
        "knowledge_review": KNOWLEDGE_REVIEW_BUDGET_SECONDS,
    }
