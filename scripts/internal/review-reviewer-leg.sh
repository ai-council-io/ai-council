#!/usr/bin/env bash
# 16y (R3) — a real reviewer, on the host worker, finds the violation planted in a supplied diff,
# and — on a LINE of work — in a stored review, where a person can mark it "not an issue".
#
# Sourced by e2e-smoke.sh and never run alone: it reads BASE, the smoke's own project id, the
# lines project section 16h built, section 15d's HOST_JOB_STATUS, smoke_curl, c and the
# PASS/FAIL/ERRORS counters the gate owns.
#
# ## Why section 16h could not say this
#
# 16h drives the supplied-diff road with an EMPTY file list, so no model is ever asked anything,
# and says why: where a judging run ends depends on what a model replies. That left the road's
# reason for existing unasserted — a change breaking a rule comes back with a finding ON the line
# that breaks it. Every link of that road failed live on 2026-09-22/23 with every unit test green:
# the reviewer answered in prose and the group was dropped (ADR-138), it stood in an empty directory
# while signed as "sighted" (ADR-130), the base check fetched the caller's remote anonymously
# (ADR-129). None of those is visible without a model on the other end.
#
# ## What is asserted — none of it depends on the model's wording
#
#   review-reviewer[rule-planted]      the leg's own rule is accepted. A marker of its own so a
#                                      refused setup is never read as a blind reviewer.
#   review-reviewer[dispatched]        a run id comes back.
#   review-reviewer[finished]          COMPLETED inside the budget. FAILED, UNKNOWN, UNDETERMINED
#                                      and still-RUNNING are all red, printed with the run's cause.
#   review-reviewer[every-unit-judged] checked >= 1 and failed = 0: no group lost to a timeout, a
#                                      refusal or an answer the reader could not use. Since worker
#                                      contract v6 (ADR-142) a unit also fails when the reviewer
#                                      does not declare it `reviewed` in `examined` — its "could
#                                      not review" and its silence both count — so a green leg
#                                      says the REAL reviewer vouched for the planted file. What
#                                      it cannot see is the "could not" branch itself: the product
#                                      never sends a unit without material, so nothing here asks
#                                      a model something it cannot judge. That branch is held by
#                                      unit tests and by the decline probe recorded in ADR-142.
#   review-reviewer[finds-the-planted-violation]
#                                      a finding PLACED on the planted line. Deliberately not
#                                      "at least one finding": the rules every project is seeded
#                                      with (test-driven development among them) can raise findings
#                                      on any diff, so a count would pass on a reviewer that never
#                                      read the planted rule. A place comes from a verbatim quote
#                                      matched against the hunk, so only a judgement about THAT
#                                      line lands on it.
#   review-reviewer[finding-shows-its-code]
#                                      the planted finding carries a name (`title`) and the code it
#                                      was placed on (`excerpt`), whose quoted lines cover the
#                                      planted line (ADR-160). Neither depends on wording: the schema
#                                      the CLI holds the reviewer to demands a non-empty title, and
#                                      the excerpt is cut by review-service from the hunk the quote
#                                      matched — a finding placed on a line always has one.
#   review-reviewer[second-pass-performed]
#                                      the second pass re-checked the findings — the answer a
#                                      publisher reads before posting anything unconfirmed.
#   review-reviewer[signed-by-the-model-in-force]
#                                      the run is signed by the model the project's settings
#                                      name (ADR-165). The smoke's project never chooses one, so
#                                      this is the DEFAULT the server names — read from the
#                                      product, never a literal here.
#
# ## The same rule on a line of work (ADR-162)
#
# The supplied road keeps its findings in the RUN's answer only: nothing is stored on a line,
# so there is nothing a person could mark. "Not an issue" lives on a line's STORED review, and
# the one line a review can run on is 16h's `smoke/active-line` — whose commit plants the same
# literal (`run-tests.sh`, `review_active_line.py:4`). So the leg plants the rule in 16h's
# project too, reviews that line with the real model, and then does what a person does:
#
#   review-reviewer[line-reviewer-chosen]
#                                      the leg CHOOSES the line's reviewer the way a person does
#                                      in Settings > Code review (ADR-165): the model the server
#                                      marks default (or SMOKE_REVIEW_MODEL) and Russian (or
#                                      SMOKE_REVIEW_LANGUAGE) — a language the default is not, so
#                                      a product that ignored the choice cannot pass by writing
#                                      English. A marker of its own: a refused choice is never
#                                      read as a reviewer that wrote in the wrong language.
#   review-reviewer[line-rule-planted] / [line-dispatched] / [line-finished]
#                                      as above, on the line road — which also holds the SIGHTED
#                                      reviewer, standing in the commit's tree.
#   review-reviewer[line-finds-the-planted-violation]
#                                      the STORED review of the line holds a finding placed on
#                                      review_active_line.py:4.
#   review-reviewer[line-signed-by-the-project-model]
#                                      the stored review names the model the leg chose.
#   review-reviewer[line-answered-by-the-project-model]
#                                      the model the ENDPOINT said answered (coverage.answered_by,
#                                      ADR-166) is exactly the one chosen. Empty is red too: it
#                                      means who answered never travelled from the worker to the
#                                      stored review — the check a gateway mismatch depends on.
#                                      That the worker reads the endpoint's word rather than the
#                                      request's echo is 16zc's, where a mismatch can be staged.
#   review-reviewer[line-written-in-the-project-language]
#                                      every stored finding's title AND judgement carry the
#                                      chosen language's script (Cyrillic for Russian). A
#                                      language this gate cannot tell from English by its script
#                                      (de, fr, es) is declared not evaluated, never passed.
#   review-reviewer[not-an-issue-stops-blocking]
#                                      marked "not an issue": the review queue — what the change's
#                                      card and its merge check read — no longer counts it in
#                                      `by_severity`, counts it in `dismissed_count`, and the
#                                      line's review state carries the mark on the finding.
#   review-reviewer[restore-brings-it-back]
#                                      restored: the counts are what they were before the mark.
#
# ## A finding the second pass never confirmed is judged again, once (ADR-170)
#
# Then, on the same line and before the rule is dropped (a changed rulebook would explain the
# retry by "different inputs" instead), the leg makes the planted finding look the way a REFUSED
# second pass leaves it — `second_pass: not_performed`, written through the stack's Neo4j
# (`docker exec`), because a gate cannot make a model refuse on demand — and reviews the line
# twice more:
#
#   review-reviewer[recheck-stamp-planted]
#                                      the write reached the line's finding (>= 1): a leg that
#                                      stamped nothing would go on to assert about nothing.
#   review-reviewer[recheck-names-the-reason]
#                                      the STORED review — what the page reads — says the file
#                                      was judged again because "a finding it raised was never
#                                      confirmed by the second pass".
#   review-reviewer[recheck-confirms-the-finding]
#                                      no finding of the line is left `not_performed`: raised
#                                      again and confirmed, or taken off the line (a NOTE says
#                                      which — the model decides that, not the product).
#   review-reviewer[recheck-converges] the review after that makes no model call, reuses every
#                                      file, and has nothing left to explain.
#
# Skipped, declared, with no docker or no Neo4j container to write through; not evaluated when
# the line holds no finding on the planted line (`[line-finds-the-planted-violation]` is red then)
# or the restore failed (a marked finding is rightly never judged again).
#
# Skipped, declared, when 16h built no lines project (its own FAIL or SKIP says why) — a
# property of another section, never of this one's outcome.
#
# The rule is crisp on purpose — no line may carry one literal — so the judgement it asks for is
# a string match a model gets right every time. The leg tests the ROAD, not the model's taste.
# The rule is `audience: review`: it reaches the reviewer and no authoring agent, and it is
# deleted on the way out (the project that holds it is deleted by section 17 anyway).
#
# ## The skip, and why it is not the biased kind
#
# No host worker, no reviewer. The leg keys that on SECTION 15d's answer — a different job on
# the same queue — and never on its own outcome: a skip decided by "the review did not finish"
# would switch this leg off exactly where the road breaks
# (knowledge/note/86c979755e144bc3b660f7a0a36eea0b). 15d is red on its own when the worker is
# absent, so the skip hides nothing.
#
# ## Cost, stated because it is paid on every gate run
#
# Two reviewer runs here, each with a second pass: one over a one-file supplied diff — BLIND (no
# tree, no tools), so the prompt is the project's rules plus four lines — and one over 16h's
# active line, sighted, whose change is one four-line file. Since ADR-165 there is a THIRD: 16h's
# own dispatch on that line can no longer name a model the worker refuses, so it is a real review
# under the project's default. This leg waits for it to end before choosing the line's reviewer,
# because two runs on one line race for its stored review. ADR-170 adds two more on that line:
# the retry judges the one planted file again (a reviewer call and a second pass), and the review
# after it asks the model nothing.
#
# ## TO SEE IT RED — both seen live on 2026-09-23, the leg driven against the development stand
#
#   SMOKE_REVIEWER_BUDGET=1      review-reviewer[finished]: "still RUNNING after 1 s", and the
#                                three result assertions are reported as not evaluated
#   SMOKE_REVIEW_MODEL=no-such-model
#                                until ADR-165 this reached the CLI and reddened
#                                [every-unit-judged]; now the SETTING refuses it, and
#                                review-reviewer[line-reviewer-chosen] is red with the product's
#                                "is not offered" — the refusal is the promise under test
#   review-service with `excerpt=None` in `_finding_to_proto` (servicer.py)
#                                review-reviewer[finding-shows-its-code]: "no excerpt" — the
#                                mutation that drops the code on the one hop every road shares
#
# Two healthy runs the same day: six PASS in 27 s and in 165 s end to end — reviewer
# claude-opus-5 and judge claude-sonnet-5, both started with `--json-schema`, the planted finding
# on inventory/pricing.py:4. The spread is the MODEL, not the queue: the worker log shows the same
# 20 698-character prompt (14 rules) answered in 22 s once and in 157 s the next time.
#
# The signed-by and written-in markers are seen red OFFLINE, against a product that signs with
# another model or writes English under a Russian choice
# (`test_the_smoke_fails_when_the_product_is_broken.py`); live, only a broken product could.
#
# The four recheck markers are seen red OFFLINE against the answers the product gave BEFORE
# ADR-170, recorded live on PROJ-10387 on 2026-09-27 — the retry that reused the unconfirmed file
# (09:56) and the one that judged it and left the finding standing (10:54) — plus a reason kept
# off the stored review and a line that never settles
# (`test_the_recheck_step_sees_a_verdict_reused_unconfirmed.py`).
#
# Switch: SMOKE_REVIEWER_LEG=0; the recheck step alone: SMOKE_REVIEW_RECHECK=0.
# Budget: SMOKE_REVIEWER_BUDGET (default 900 s — a ceiling, not an
# estimate, sized for that spread and a host worker busy with other jobs). The line's reviewer:
# SMOKE_REVIEW_MODEL, else the model the product's own settings mark default; and
# SMOKE_REVIEW_LANGUAGE, else `ru`.

# The literal the planted rule forbids, and where 16h's active line carries it — one definition
# shared with `run-tests.sh`, which writes that line.
# shellcheck source=scripts/internal/review-planted-violation.sh
source "$(dirname "${BASH_SOURCE[0]}")/review-planted-violation.sh"
REVIEWER_PLANTED_PATH="inventory/pricing.py"
#: The hunk starts at line 1 and the planted line is its fourth new-side line.
REVIEWER_PLANTED_LINE=4

# The marker is the first argument, so the gate's marker extractor (`assert_\w+ "…"`) reads it
# off this call site like any other assertion. `actual` is a verdict word on success and a
# description of what came back otherwise, so a red line says what the run DID produce.
assert_reviewer() {
  local label="$1" actual="$2" expected="$3" detail="${4:-}"
  if [ "$actual" = "$expected" ]; then
    c green "  PASS  $label"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  $label — expected '$expected', got '$actual'"
    if [ -n "$detail" ]; then
      c red "        $detail"
    fi
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - $label: expected '$expected', got '$actual'"
  fi
  return 0
}

# `_reviewer_settings <project>` — the project's review settings as the product answers them
# (ADR-165), empty when they could not be read. The product is the one place that says what may be
# chosen and what is default; a literal here would be a second answer that drifts.
_reviewer_settings() {
  smoke_curl -s "$BASE/api/v1/projects/$1/review-settings" 2>/dev/null || true
  return 0
}

# `_reviewer_choose <project>` — chooses the project's reviewer as a person does in Settings >
# Code review, and leaves the write's own answer in REVIEWER_CHOICE_CODE / _REPLY and the choice
# in REVIEWER_CHOSEN_MODEL / _LANGUAGE. Globals and a plain call, never `$(…)`, for the reason
# `_reviewer_plant_rule` gives.
REVIEWER_CHOICE_CODE=""
REVIEWER_CHOICE_REPLY=""
REVIEWER_CHOSEN_MODEL=""
REVIEWER_CHOSEN_LANGUAGE=""
_reviewer_choose() {
  local project_id="$1" body resp
  REVIEWER_CHOSEN_MODEL="${SMOKE_REVIEW_MODEL:-}"
  if [ -z "$REVIEWER_CHOSEN_MODEL" ]; then
    REVIEWER_CHOSEN_MODEL=$(_reviewer_settings "$project_id" | python3 -c '
import json, sys
models = json.load(sys.stdin).get("models") or []
print(next((m.get("id") or "" for m in models if m.get("is_default")), ""))' \
      2>/dev/null || echo "")
  fi
  # Not English: it is the default, so a product that ignored the choice would pass on it.
  REVIEWER_CHOSEN_LANGUAGE="${SMOKE_REVIEW_LANGUAGE:-ru}"
  body=$(python3 -c 'import json, sys; print(json.dumps({"model": sys.argv[1], "language": sys.argv[2]}))' \
    "$REVIEWER_CHOSEN_MODEL" "$REVIEWER_CHOSEN_LANGUAGE" || echo "")
  resp=$(smoke_curl -s -w $'\n%{http_code}' -X PUT -H "Content-Type: application/json" \
    -d "$body" "$BASE/api/v1/projects/$project_id/review-settings" 2>/dev/null || echo "")
  REVIEWER_CHOICE_CODE="${resp##*$'\n'}"
  REVIEWER_CHOICE_REPLY="${resp%$'\n'*}"
  return 0
}

# `_reviewer_signed_by <json> <python path>` — the model a run or a stored review names.
# `_reviewer_answered_by <review-state json>` — the models `coverage.answered_by` names, sorted
# and comma-joined; empty when it names none.
_reviewer_answered_by() {
  printf '%s' "$1" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit
answered = ((d or {}).get("coverage") or {}).get("answered_by") or {}
print(",".join(sorted(answered)) if isinstance(answered, dict) else "")' 2>/dev/null || true
  return 0
}

_reviewer_signed_by() {
  printf '%s' "$1" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit
for key in sys.argv[1].split("."):
    d = (d or {}).get(key) or {}
print(d if isinstance(d, str) else "")' "$2" 2>/dev/null || true
  return 0
}

# `_reviewer_language_verdict <review-state json> <language code>` — "ok" when every stored
# finding's title AND judgement carry the language's script; "not-evaluated: <why>" when this
# gate cannot tell (a Latin-script language, no findings); otherwise what came back instead.
_reviewer_language_verdict() {
  printf '%s' "$1" | python3 -c '
import json, re, sys
lang = sys.argv[1]
scripts = {"ru": "[\u0400-\u04ff]", "zh": "[\u4e00-\u9fff]",
           "ja": "[\u3040-\u30ff\u4e00-\u9fff]", "ko": "[\uac00-\ud7af]"}
if lang not in scripts:
    print("not-evaluated: %s is not told apart from English by its script" % lang)
    raise SystemExit
try:
    findings = json.load(sys.stdin).get("findings") or []
except Exception:
    print("an unreadable review state")
    raise SystemExit
if not findings:
    print("not-evaluated: the stored review holds no finding to read")
    raise SystemExit
script = re.compile(scripts[lang])
wrong = [f.get("title") or f.get("judgement") or "" for f in findings
         if not (script.search(f.get("title") or "") and script.search(f.get("judgement") or ""))]
print("ok" if not wrong else "%d of %d finding(s) not written in %s, e.g. %r"
      % (len(wrong), len(findings), lang, wrong[0][:80]))' "$2" 2>/dev/null || echo "unreadable"
  return 0
}

# Everything the collected run says, reduced to the verdict each assertion reads. One python
# pass over one body, so no assertion can read a different answer than its neighbours.
_reviewer_verdicts() {
  local run="$1"
  printf '%s' "$run" | python3 -c '
import json, sys
path, line = sys.argv[1], int(sys.argv[2])
try:
    run = json.load(sys.stdin)
except Exception:
    run = {}
result = run.get("result") or {}
coverage = result.get("coverage") or {}
checked, failed = coverage.get("checked") or 0, coverage.get("failed") or 0
if checked >= 1 and failed == 0:
    print("judged=ok")
else:
    print("judged=checked %s, failed %s, reasons %s"
          % (checked, failed, json.dumps(coverage.get("reasons") or {})))
findings = result.get("findings") or []
places = [(p.get("file_path"), p.get("line"))
          for f in findings for p in (f.get("places") or [])]
if (path, line) in places:
    print("planted=found")
else:
    where = ", ".join("%s:%s" % p for p in places) or "nowhere"
    print("planted=not on %s:%s — %d finding(s), placed at %s" % (path, line, len(findings), where))
on_line = [f for f in findings
           if (path, line) in [(p.get("file_path"), p.get("line")) for p in (f.get("places") or [])]]
if on_line:
    finding = on_line[0]
    excerpt = finding.get("excerpt") or {}
    missing = []
    if not str(finding.get("title") or "").strip():
        missing.append("no title")
    if not excerpt:
        missing.append("no excerpt")
    elif not (excerpt.get("focus_first") or 0) <= line <= (excerpt.get("focus_last") or 0):
        missing.append("the excerpt quotes lines %s-%s, not line %s"
                       % (excerpt.get("focus_first"), excerpt.get("focus_last"), line))
    print("shows=" + (", ".join(missing) or "ok"))
print("pass=" + ((result.get("second_pass") or {}).get("outcome") or "absent"))
' "$REVIEWER_PLANTED_PATH" "$REVIEWER_PLANTED_LINE" 2>/dev/null || true
  return 0
}

_reviewer_drop_rule() {
  local project_id="$1" fqn="$2" code
  if [ -z "$fqn" ]; then
    return 0
  fi
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    "$BASE/api/v1/projects/$project_id/conventions/$fqn" 2>/dev/null || echo "000")
  case "$code" in
    2??) ;;
    *)
      # Not a FAIL: the rule dies with the smoke project in section 17. But the write's own
      # verdict is printed rather than swallowed — `|| true` on a write deletes the verdict.
      warn "review-reviewer: the planted rule was not deleted (HTTP $code)" \
        "it goes with the smoke project in section 17; rule $fqn" ;;
  esac
  return 0
}

review_reviewer_leg() {
  local project_id="$1"
  if [ -z "$project_id" ]; then
    c yellow "  SKIP  review-reviewer — no smoke project to plant a rule in (section 9 created none)"
    return 0
  fi
  if [ "${HOST_JOB_STATUS:-}" != "200" ]; then
    c yellow "  SKIP  review-reviewer — section 15d found no host worker answering (HTTP ${HOST_JOB_STATUS:-none}),"
    c yellow "        so no reviewer can run; 15d's own FAIL above is the finding"
    return 0
  fi
  # --- the rule the diff breaks ------------------------------------------------
  _reviewer_plant_rule "$project_id"
  assert_status "review-reviewer[rule-planted]: the rule the diff breaks is accepted" \
    "201" "${REVIEWER_RULE_CODE:-000}" "$REVIEWER_RULE_REPLY"
  if [ "$REVIEWER_RULE_CODE" = "201" ]; then
    local rule_fqn="$REVIEWER_RULE_FQN"
    _review_reviewer_run "$project_id"
    _reviewer_drop_rule "$project_id" "$rule_fqn"
  fi

  # The lines project, and 16h's run on its active line when 16h started one.
  _review_reviewer_on_a_line "${2:-}" "${3:-}"
  return 0
}

# `_reviewer_plant_rule <project>` — plants the rule the planted line breaks, and leaves the
# write's own answer in REVIEWER_RULE_CODE / _REPLY / _FQN for the caller's marker. Globals and
# a plain call, never `$(…)`: a command substitution is a subshell, and what it sets is lost.
REVIEWER_RULE_CODE=""
REVIEWER_RULE_REPLY=""
REVIEWER_RULE_FQN=""
_reviewer_plant_rule() {
  local project_id="$1" rule_body rule_resp
  REVIEWER_RULE_CODE=""
  REVIEWER_RULE_REPLY=""
  REVIEWER_RULE_FQN=""
  rule_body=$(python3 -c '
import json, sys
token = sys.argv[1]
print(json.dumps({
    "name": "Release gate probe: the planted marker never ships",
    "description": (
        "MUST: no line of source code may contain the literal " + token + ". The release gate "
        "plants it in a change to prove that review reports a line breaking a project rule; "
        "any line carrying it violates this rule."
    ),
    "severity": "must", "category": "code", "scope": "project", "audience": "review",
}))' "$REVIEWER_PLANTED_TOKEN" || echo "")
  rule_resp=$(smoke_curl -s -w $'\n%{http_code}' -X POST -H "Content-Type: application/json" \
    -d "$rule_body" "$BASE/api/v1/projects/$project_id/conventions" 2>/dev/null || echo "")
  REVIEWER_RULE_CODE="${rule_resp##*$'\n'}"
  REVIEWER_RULE_REPLY="${rule_resp%$'\n'*}"
  REVIEWER_RULE_FQN=$(printf '%s' "$REVIEWER_RULE_REPLY" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("fqn") or "")' 2>/dev/null || echo "")
  return 0
}

_review_reviewer_run() {
  local project_id="$1"
  # Who the run will be signed by: the model the project's settings name. This project never
  # chose one, so it is the default the server names (ADR-165) — read before the dispatch.
  local in_force
  in_force=$(_reviewer_signed_by "$(_reviewer_settings "$project_id")" "model")
  # --- the change that breaks it -----------------------------------------------
  local diff dispatch run_id
  diff=$(python3 -c '
import json, sys
path, token = sys.argv[1], sys.argv[2]
print(json.dumps({
    "files": [{"operation": "added", "path": path}],
    "hunks": [{"file_path": path, "new_start": 1, "lines": [
        "+def price_with_tax(amount):",
        "+    return round(amount * 1.2, 2)",
        "+",
        "+RELEASE_MARKER = \"" + token + "\"",
    ]}],
}))' "$REVIEWER_PLANTED_PATH" "$REVIEWER_PLANTED_TOKEN" || echo "")
  dispatch=$(smoke_curl -s -X POST -H "Content-Type: application/json" -d "$diff" \
    "$BASE/api/v1/projects/$project_id/review-supplied-diff" 2>/dev/null || echo "")
  run_id=$(printf '%s' "$dispatch" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("run_id") or "")' 2>/dev/null || echo "")
  local refused
  refused=$(printf '%s' "$dispatch" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("unavailable_reason") or "")' 2>/dev/null || echo "")
  assert_reviewer "review-reviewer[dispatched]: a review of the planted diff started" \
    "$([ -n "$run_id" ] && echo started || echo "no run id")" "started" \
    "the product said: ${refused:-${dispatch:0:300}}"
  if [ -z "$run_id" ]; then
    return 0
  fi

  # --- wait for it, bounded ----------------------------------------------------
  local budget="${SMOKE_REVIEWER_BUDGET:-900}" run="" state="" why=""
  _reviewer_wait "$project_id" "$run_id"
  run="$REVIEWER_RUN"
  state="$REVIEWER_STATE"
  why="$REVIEWER_WHY"
  assert_reviewer "review-reviewer[finished]: the run COMPLETED inside ${budget} s" \
    "${state:-no state}" "COMPLETED" "${why:-the run carried no cause}"
  if [ "$state" != "COMPLETED" ]; then
    # Nothing below is evaluated on a run that did not complete: three more reds with one
    # cause would make a reader hunt for three defects.
    c yellow "        (the three assertions on the run's result were not evaluated)"
    return 0
  fi

  # --- what it found -----------------------------------------------------------
  local verdicts judged planted shows second
  verdicts=$(_reviewer_verdicts "$run")
  judged=$(printf '%s\n' "$verdicts" | sed -n 's/^judged=//p')
  planted=$(printf '%s\n' "$verdicts" | sed -n 's/^planted=//p')
  shows=$(printf '%s\n' "$verdicts" | sed -n 's/^shows=//p')
  second=$(printf '%s\n' "$verdicts" | sed -n 's/^pass=//p')
  assert_reviewer "review-reviewer[every-unit-judged]: every unit was judged, none failed" \
    "${judged:-unreadable}" "ok"
  if [ "$judged" = "ok" ]; then
    assert_reviewer "review-reviewer[finds-the-planted-violation]: a finding sits on the planted line" \
      "${planted:-unreadable}" "found"
    if [ "$planted" = "found" ]; then
      assert_reviewer "review-reviewer[finding-shows-its-code]: the planted finding has a name and the code it was placed on" \
        "${shows:-unreadable}" "ok"
    else
      # No finding on the planted line, so there is nothing whose name and code to read —
      # the red above already says why, and a second red would name the same cause.
      c yellow "        (the finding's name and code were not evaluated: no finding on the planted line)"
    fi
  else
    # The diff has ONE unit, so a unit that was not judged is the one carrying the planted
    # line, and "no finding there" would be the same cause reported twice. Seen live: a bad
    # model failed the unit and, before this branch, reddened both markers.
    c yellow "        (the planted-line assertion was not evaluated: its unit was not judged)"
  fi
  assert_reviewer "review-reviewer[second-pass-performed]: the findings were checked a second time" \
    "${second:-unreadable}" "performed"
  local signed
  signed=$(_reviewer_signed_by "$run" "result.coverage.reviewer_model")
  assert_reviewer "review-reviewer[signed-by-the-model-in-force]: the run is signed by the model the project's settings name" \
    "${signed:-nobody}" "${in_force:-the settings could not be read}" \
    "GET review-settings named ${in_force:-nothing}; the run is signed by ${signed:-nobody}"
  return 0
}

# `_reviewer_wait <project> <run_id>` — polls the run until it names a state other than RUNNING,
# or the budget runs out. Leaves the last answer in REVIEWER_RUN, its state in REVIEWER_STATE and
# the cause a red line prints in REVIEWER_WHY. An empty read is NOT an answer: one refused
# connection while a container restarts must not end the wait, so only a named state does.
REVIEWER_RUN=""
REVIEWER_STATE=""
REVIEWER_WHY=""
_reviewer_wait() {
  local project_id="$1" run_id="$2"
  local budget="${SMOKE_REVIEWER_BUDGET:-900}" poll="${SMOKE_REVIEWER_POLL:-5}"
  local deadline=$((SECONDS + budget))
  REVIEWER_RUN=""
  REVIEWER_STATE=""
  while :; do
    REVIEWER_RUN=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/review-runs/$run_id" \
      2>/dev/null || echo "")
    REVIEWER_STATE=$(printf '%s' "$REVIEWER_RUN" | python3 -c \
      'import json,sys; print(json.load(sys.stdin).get("state") or "")' 2>/dev/null || echo "")
    if [ -n "$REVIEWER_STATE" ] && [ "$REVIEWER_STATE" != "RUNNING" ]; then
      break
    fi
    if [ "$SECONDS" -ge "$deadline" ]; then
      break
    fi
    sleep "$poll"
  done
  REVIEWER_WHY=$(printf '%s' "$REVIEWER_RUN" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("failure_reason") or "")' 2>/dev/null || echo "")
  if [ "$REVIEWER_STATE" = "RUNNING" ] || [ -z "$REVIEWER_STATE" ]; then
    REVIEWER_WHY="still ${REVIEWER_STATE:-unanswered} after ${budget} s — this leg's own runs took 27 s and 165 s on the development stand"
  fi
  return 0
}

# --- the same rule on a line of work (ADR-162) ----------------------------------

_review_reviewer_on_a_line() {
  local project_id="$1" lines_run_id="${2:-}"
  if [ -z "$project_id" ]; then
    c yellow "  SKIP  review-reviewer on a line — section 16h built no lines project, so there is no"
    c yellow "        stored review to mark; 16h's own FAIL or SKIP above says why"
    return 0
  fi
  # The line's repository, from the project's own branch listing — as 16h addresses it. A
  # local project answers `repositories: []`, so the project record cannot name it.
  local repo_id
  repo_id=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/branches" 2>/dev/null | python3 -c '
import json, sys
d = json.load(sys.stdin)
rows = d.get("branches") if isinstance(d, dict) else d
print(next((r.get("repo_id") for r in rows or [] if r.get("name") == sys.argv[1]), "") or "")' \
    "$REVIEWER_LINE_BRANCH" 2>/dev/null || echo "")
  if [ -z "$repo_id" ]; then
    c yellow "  SKIP  review-reviewer on a line — 16h's project lists no $REVIEWER_LINE_BRANCH;"
    c yellow "        16h's review-lines[lines-recorded] above says why"
    return 0
  fi
  # 16h's own run on this line, when it started one, ends first: it is a real review under the
  # project's default since ADR-165, and two runs on one line race for its stored review — the
  # later one would decide what every assertion below reads.
  if [ -n "$lines_run_id" ]; then
    _reviewer_wait "$project_id" "$lines_run_id"
    if [ "$REVIEWER_STATE" = "RUNNING" ] || [ -z "$REVIEWER_STATE" ]; then
      c yellow "  NOTE  16h's run on $REVIEWER_LINE_BRANCH is ${REVIEWER_STATE:-unanswered} after the leg's"
      c yellow "        budget; this review may share the line with it"
    fi
  fi
  _reviewer_choose "$project_id"
  assert_status "review-reviewer[line-reviewer-chosen]: the project takes the reviewer the leg chooses" \
    "200" "${REVIEWER_CHOICE_CODE:-000}" "$REVIEWER_CHOICE_REPLY"
  if [ "$REVIEWER_CHOICE_CODE" != "200" ]; then
    c yellow "        (the line was not reviewed: no reviewer was chosen for it)"
    return 0
  fi
  _reviewer_plant_rule "$project_id"
  assert_status "review-reviewer[line-rule-planted]: the rule is accepted on 16h's lines project" \
    "201" "${REVIEWER_RULE_CODE:-000}" "$REVIEWER_RULE_REPLY"
  if [ "$REVIEWER_RULE_CODE" != "201" ]; then
    return 0
  fi
  local rule_fqn="$REVIEWER_RULE_FQN"
  _review_reviewer_line_run "$project_id" "$repo_id"
  _reviewer_drop_rule "$project_id" "$rule_fqn"
  return 0
}

# `_reviewer_line_finding <review-state json>` — the fingerprint of the stored finding placed on
# the planted line, then " marked" when it carries a "not an issue" mark; empty when none is.
_reviewer_line_finding() {
  printf '%s' "$1" | python3 -c '
import json, sys
path, line = sys.argv[1], int(sys.argv[2])
try:
    state = json.load(sys.stdin)
except Exception:
    raise SystemExit
for f in state.get("findings") or []:
    if (path, line) in [(p.get("file_path"), p.get("line")) for p in (f.get("places") or [])]:
        print(f.get("fingerprint", "") + (" marked" if f.get("dismissal") else ""))
        break
' "$REVIEWER_LINE_PATH" "$REVIEWER_LINE_LINE" 2>/dev/null || true
  return 0
}

# `_reviewer_line_counts <project> <repo>` — what the review queue says about the line: the open
# findings it grades (`by_severity`, what the change's card and merge check read) and the ones
# marked not an issue. "counted=N dismissed=M", or a sentence saying what came back instead.
_reviewer_line_counts() {
  smoke_curl -s "$BASE/api/v1/projects/$1/review-queue" 2>/dev/null | python3 -c '
import json, sys
repo, branch = sys.argv[1], sys.argv[2]
try:
    queue = json.load(sys.stdin)
except Exception:
    print("an unreadable queue"); raise SystemExit
for row in queue.get("lines") or []:
    if row.get("repo_id") == repo and row.get("branch") == branch:
        print("counted=%d dismissed=%d" % (
            sum((row.get("by_severity") or {}).values()), row.get("dismissed_count") or 0))
        break
else:
    print("the queue lists no row for " + branch)
' "$2" "$REVIEWER_LINE_BRANCH" 2>/dev/null || echo "an unreadable queue"
  return 0
}

# `_reviewer_mark_verdict <code> <before> <after> <finding after>` — "ok" when the mark was taken,
# the queue moved the finding from its grades to `dismissed_count`, and the review state carries
# the mark; otherwise the one sentence saying which of those did not happen.
_reviewer_mark_verdict() {
  python3 -c '
import re, sys
code, before, after, marked = sys.argv[1:5]
def counts(text):
    m = re.fullmatch(r"counted=(\d+) dismissed=(\d+)", text)
    return (int(m.group(1)), int(m.group(2))) if m else None
b, a = counts(before), counts(after)
if code != "200":
    print("the mark was refused (HTTP %s)" % code)
elif b is None or a is None:
    print("the queue said: before %r, after %r" % (before, after))
elif a != (b[0] - 1, b[1] + 1):
    print("before the mark %s, after it %s" % (before, after))
elif not marked.endswith(" marked"):
    print("the queue moved, but the review state carries no mark on the finding")
else:
    print("ok")' "$1" "$2" "$3" "$4" 2>/dev/null || echo "unreadable"
  return 0
}

# `_reviewer_dispatch <line url>` — asks for a review of the line. An empty body: the reviewer is
# the one chosen for the project, not the caller's. Leaves the reply in REVIEWER_DISPATCH and the
# run id in REVIEWER_RUN_ID (empty when none came back) — globals, not output, because a caller
# reading both from `$(…)` would lose whichever the subshell set.
REVIEWER_DISPATCH=""
REVIEWER_RUN_ID=""
_reviewer_dispatch() {
  REVIEWER_DISPATCH=$(smoke_curl -s -X POST -H "Content-Type: application/json" \
    -d '{}' "$1/review-branch" 2>/dev/null || echo "")
  REVIEWER_RUN_ID=$(printf '%s' "$REVIEWER_DISPATCH" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("run_id") or "")' 2>/dev/null || echo "")
  return 0
}

# --- a finding the second pass never confirmed is judged again, once (ADR-170) --------------

# The reason the product stores for it — `reconcile.UNCONFIRMED_BY_SECOND_PASS`. A unit test holds
# this literal equal to the product's constant, so a reworded reason reddens a test, not this leg.
REVIEWER_UNCONFIRMED_REASON="a finding it raised was never confirmed by the second pass"

# `_reviewer_plant_unconfirmed <project> <fingerprint>` — writes onto the line's finding the stamp a
# second pass that never answered leaves behind (`second_pass: not_performed`; measured on
# PROJ-10387, 2026-09-26, when the model's weekly limit refused it). The gate cannot make a model
# refuse on demand, so it writes that state itself, into the stack's own Neo4j — the one place the
# review reads it back from — scoped to this project's overlays and to the one fingerprint 16y
# just read off the stored review. Prints how many findings it stamped, "skip: <why>" when there
# is nothing to write through, or "error: <why>" when the write itself failed.
_reviewer_plant_unconfirmed() {
  local project_id="$1" fp="$2" cid="" out="" last=""
  local -a cids=()
  if ! [[ "$fp" =~ ^[0-9a-f]+$ ]]; then
    echo "error: the stored finding's fingerprint is not hex: '$fp'"
    return 0
  fi
  if ! command -v docker >/dev/null 2>&1; then
    echo "skip: no docker on this host"
    return 0
  fi
  mapfile -t cids < <(docker ps -q --filter "label=com.docker.compose.service=neo4j" 2>/dev/null || true)
  cid="${cids[0]:-}"
  if [ -z "$cid" ]; then
    echo "skip: no neo4j container of this stack"
    return 0
  fi
  # Parameters, never values pasted into the text: the query that runs is the one written here.
  out=$(printf '%s\n' "MATCH (f:Finding {source_kind: 'model', fingerprint: \$fp}) WHERE f.project_id STARTS WITH \$prefix SET f.second_pass = 'not_performed' RETURN count(f) AS n;" \
    | docker exec -i "$cid" sh -c \
      'cypher-shell -u "${NEO4J_AUTH%%/*}" -p "${NEO4J_AUTH#*/}" --format plain --param "fp => \"$1\"" --param "prefix => \"$2\""' \
      _ "$fp" "$project_id::overlay/" 2>&1) || {
    echo "error: the write through cypher-shell failed: ${out:0:300}"
    return 0
  }
  last="${out##*$'\n'}"
  if [[ "$last" =~ ^[0-9]+$ ]]; then
    echo "$last"
  else
    echo "error: cypher-shell answered: ${out:0:300}"
  fi
  return 0
}

# `_reviewer_recheck_reason <review-state json>` — "named" when the STORED review (what the page
# reads) says the file was judged again because its finding was never confirmed; otherwise what it
# says instead.
_reviewer_recheck_reason() {
  printf '%s' "$1" | python3 -c '
import json, sys
reason = sys.argv[1]
try:
    coverage = json.load(sys.stdin).get("coverage") or {}
except Exception:
    print("an unreadable review state"); raise SystemExit
said = coverage.get("rechecked_because") or {}
if said.get(reason, 0) >= 1:
    print("named")
else:
    print("the stored review says %s (reused %s of %s)" % (
        json.dumps(said) if said else "nothing about why", coverage.get("reused"), coverage.get("selected")))
' "$REVIEWER_UNCONFIRMED_REASON" 2>/dev/null || echo "an unreadable review state"
  return 0
}

# `_reviewer_unconfirmed_left <review-state json> <fingerprint>` — "confirmed" when no finding of the
# line is left `not_performed`, followed by which way it went; otherwise which findings are.
_reviewer_unconfirmed_left() {
  printf '%s' "$1" | python3 -c '
import json, sys
fp = sys.argv[1]
try:
    findings = json.load(sys.stdin).get("findings") or []
except Exception:
    print("an unreadable review state"); raise SystemExit
left = [f for f in findings if f.get("second_pass") == "not_performed"]
if left:
    print("%d finding(s) still not_performed: %s" % (
        len(left), "; ".join(f.get("title") or f.get("fingerprint", "")[:12] for f in left)))
elif any(f.get("fingerprint") == fp for f in findings):
    print("confirmed the reviewer raised it again, and the second pass confirmed it")
else:
    print("confirmed the reviewer did not raise it again, and the review took it off the line")
' "$2" 2>/dev/null || echo "an unreadable review state"
  return 0
}

# `_reviewer_converged <run json> <review-state json>` — "converged" when the review after the
# retry asked the model nothing and reused every file with nothing left to explain; otherwise what
# it did instead.
_reviewer_converged() {
  python3 -c '
import json, sys
try:
    run, state = json.loads(sys.argv[1]), json.loads(sys.argv[2])
except Exception:
    print("an unreadable answer"); raise SystemExit
coverage = state.get("coverage") or {}
calls = run.get("calls_total")
said = coverage.get("rechecked_because") or {}
if calls == 0 and coverage.get("reused") == coverage.get("selected") and not said:
    print("converged")
else:
    print("the review after it made %s model call(s), reused %s of %s, and judged again because %s" % (
        calls, coverage.get("reused"), coverage.get("selected"), json.dumps(said) if said else "nothing"))
' "$1" "$2" 2>/dev/null || echo "an unreadable answer"
  return 0
}

# `_review_reviewer_recheck <project> <line url> <fingerprint>` — ADR-170, on the line 16y just
# reviewed: the planted finding is made to look as a refused second pass leaves it, the line is
# reviewed again, and then once more.
_review_reviewer_recheck() {
  local project_id="$1" line_url="$2" fp="$3"
  local planted run_id stored left converged
  if [ "${SMOKE_REVIEW_RECHECK:-1}" = "0" ]; then
    c yellow "  SKIP  review-reviewer[recheck-…] (SMOKE_REVIEW_RECHECK=0) — that a finding the second pass never confirmed is judged again is NOT verified on this run"
    return 0
  fi
  planted=$(_reviewer_plant_unconfirmed "$project_id" "$fp")
  case "$planted" in
    skip:*)
      c yellow "  SKIP  review-reviewer[recheck-…] — ${planted#skip: }, so the state a refused second pass leaves could not be written: the retry is NOT verified on this run"
      return 0 ;;
  esac
  assert_reviewer "review-reviewer[recheck-stamp-planted]: the stamp a refused second pass leaves is on the line's finding" \
    "$(case "$planted" in ''|*[!0-9]*) echo "${planted:-nothing}" ;; 0) echo "0 findings stamped" ;; *) echo planted ;; esac)" \
    "planted"
  case "$planted" in
    ''|*[!0-9]*|0)
      c yellow "        (the retry was not evaluated: nothing on the line waits for a second pass)"
      return 0 ;;
  esac

  # --- reviewed again: the file comes back, and the stored review says why --------------
  _reviewer_dispatch "$line_url"
  run_id="$REVIEWER_RUN_ID"
  if [ -n "$run_id" ]; then
    _reviewer_wait "$project_id" "$run_id"
  fi
  if [ -z "$run_id" ] || [ "$REVIEWER_STATE" != "COMPLETED" ]; then
    assert_reviewer "review-reviewer[recheck-names-the-reason]: the stored review says why the file was judged again" \
      "$([ -n "$run_id" ] && echo "the review again is ${REVIEWER_STATE:-unanswered}" || echo "the review again did not start")" \
      "named" "${REVIEWER_WHY:-${REVIEWER_DISPATCH:0:300}}"
    c yellow "        (whether the finding was confirmed, and whether the line converges, were not evaluated)"
    return 0
  fi
  stored=$(smoke_curl -s "$line_url/review-state" 2>/dev/null || echo "")
  assert_reviewer "review-reviewer[recheck-names-the-reason]: the stored review says why the file was judged again" \
    "$(_reviewer_recheck_reason "$stored")" "named"
  left=$(_reviewer_unconfirmed_left "$stored" "$fp")
  assert_reviewer "review-reviewer[recheck-confirms-the-finding]: no finding of the line is left unconfirmed" \
    "${left%% *}" "confirmed" "$left"
  if [ "${left%% *}" = "confirmed" ]; then
    c yellow "  NOTE  ${left#confirmed }"
  fi

  # --- and the review after that asks the model nothing ---------------------------------
  _reviewer_dispatch "$line_url"
  run_id="$REVIEWER_RUN_ID"
  if [ -n "$run_id" ]; then
    _reviewer_wait "$project_id" "$run_id"
  fi
  if [ -z "$run_id" ] || [ "$REVIEWER_STATE" != "COMPLETED" ]; then
    converged="$([ -n "$run_id" ] && echo "the review after it is ${REVIEWER_STATE:-unanswered}" || echo "the review after it did not start")"
  else
    converged=$(_reviewer_converged "$REVIEWER_RUN" \
      "$(smoke_curl -s "$line_url/review-state" 2>/dev/null || echo "")")
  fi
  assert_reviewer "review-reviewer[recheck-converges]: the review after that asks the model nothing" \
    "$converged" "converged"
  return 0
}

_review_reviewer_line_run() {
  local project_id="$1" repo_id="$2"
  local line_url="$BASE/api/v1/projects/$project_id/repos/$repo_id/branches/$REVIEWER_LINE_BRANCH"
  local dispatch run_id refused
  _reviewer_dispatch "$line_url"
  dispatch="$REVIEWER_DISPATCH"
  run_id="$REVIEWER_RUN_ID"
  refused=$(printf '%s' "$dispatch" | python3 -c \
    'import json,sys; print(json.load(sys.stdin).get("unavailable_reason") or "")' 2>/dev/null || echo "")
  assert_reviewer "review-reviewer[line-dispatched]: a review of the active line started" \
    "$([ -n "$run_id" ] && echo started || echo "no run id")" "started" \
    "the product said: ${refused:-${dispatch:0:300}}"
  if [ -z "$run_id" ]; then
    return 0
  fi

  local budget="${SMOKE_REVIEWER_BUDGET:-900}"
  _reviewer_wait "$project_id" "$run_id"
  assert_reviewer "review-reviewer[line-finished]: the line's run COMPLETED inside ${budget} s" \
    "${REVIEWER_STATE:-no state}" "COMPLETED" "${REVIEWER_WHY:-the run carried no cause}"
  if [ "$REVIEWER_STATE" != "COMPLETED" ]; then
    c yellow "        (the line's stored review and its marks were not evaluated)"
    return 0
  fi

  # --- the STORED review holds the finding -----------------------------------------
  local stored found fp
  stored=$(smoke_curl -s "$line_url/review-state" 2>/dev/null || echo "")
  found=$(_reviewer_line_finding "$stored")
  fp="${found%% *}"
  assert_reviewer "review-reviewer[line-finds-the-planted-violation]: the line's stored review holds a finding on the planted line" \
    "$([ -n "$fp" ] && echo found || echo "no finding on $REVIEWER_LINE_PATH:$REVIEWER_LINE_LINE")" "found"

  # --- by the reviewer the project chose, in its language (ADR-165) -----------------
  local signed language
  signed=$(_reviewer_signed_by "$stored" "coverage.reviewer_model")
  assert_reviewer "review-reviewer[line-signed-by-the-project-model]: the stored review is signed by the model the project chose" \
    "${signed:-nobody}" "$REVIEWER_CHOSEN_MODEL"
  # ...and ANSWERED by it, in the endpoint's own word (ADR-166).
  local answered
  answered=$(_reviewer_answered_by "$stored")
  assert_reviewer "review-reviewer[line-answered-by-the-project-model]: the model the endpoint said answered is the one the project chose" \
    "${answered:-nobody}" "$REVIEWER_CHOSEN_MODEL"
  language=$(_reviewer_language_verdict "$stored" "$REVIEWER_CHOSEN_LANGUAGE")
  case "$language" in
    not-evaluated:*)
      c yellow "  NOTE  review-reviewer[line-written-in-the-project-language] not evaluated — ${language#not-evaluated: }" ;;
    *)
      assert_reviewer "review-reviewer[line-written-in-the-project-language]: the stored findings are written in the language the project chose" \
        "$language" "ok" ;;
  esac
  if [ -z "$fp" ]; then
    c yellow "        (not an issue was not evaluated: nothing on the planted line to mark)"
    return 0
  fi

  # --- a person marks it not an issue ----------------------------------------------
  local before after code marked verdict
  before=$(_reviewer_line_counts "$project_id" "$repo_id")
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X POST -H "Content-Type: application/json" \
    -d "{\"fingerprint\":\"$fp\"}" "$line_url/dismissals" 2>/dev/null || echo "000")
  after=$(_reviewer_line_counts "$project_id" "$repo_id")
  marked=$(_reviewer_line_finding "$(smoke_curl -s "$line_url/review-state" 2>/dev/null || echo "")")
  verdict=$(_reviewer_mark_verdict "$code" "$before" "$after" "$marked")
  assert_reviewer "review-reviewer[not-an-issue-stops-blocking]: marked, the finding leaves the counts the merge check reads" \
    "$verdict" "ok"

  # --- and restores it -------------------------------------------------------------
  local restored
  code=$(smoke_curl -s -o /dev/null -w "%{http_code}" -X DELETE \
    "$line_url/dismissals/$fp" 2>/dev/null || echo "000")
  restored=$(_reviewer_line_counts "$project_id" "$repo_id")
  if [ "$code" != "200" ]; then
    verdict="the restore was refused (HTTP $code)"
  elif [ "$restored" != "$before" ]; then
    verdict="before the mark $before, after the restore $restored"
  else
    verdict="ok"
  fi
  assert_reviewer "review-reviewer[restore-brings-it-back]: restored, the counts are what they were" \
    "$verdict" "ok"

  # --- a finding the second pass never confirmed is judged again (ADR-170) ---------------
  # Here, before 16y drops its rule: a changed rulebook moves every unit's fingerprint, and the
  # retry would then be explained by "different inputs" — the reason ADR-170's comes after.
  if [ "$verdict" = "ok" ]; then
    _review_reviewer_recheck "$project_id" "$line_url" "$fp"
  else
    c yellow "  NOTE  review-reviewer[recheck-…] not evaluated — the finding may still be marked not an issue, and the product rightly never judges a marked finding again"
  fi
  return 0
}
