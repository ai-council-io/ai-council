#!/usr/bin/env bash
# Section 16zzm — the defect register answers how many defects are open, never takes a defect without a status,
# never takes one whose title says its status, and names the commit that says it fixes an open defect (ADR-234,
# program DF, items DF-4.2, DF-7.2 and DF-7.5).
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN counters this file
# increments. Run alone, it defines a function and exits 0 having asserted nothing
# (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## What it does
#
# On a project of its own — created here, owned by the shell until it is gone (smoke-projects.sh), never analysed,
# on a git repository the leg builds in the empty directory it is handed (SMOKE_DEFECT_FIX_HOST_PATH) — the leg calls
# the register's MCP tools on the RUNNING mcp-server, as an agent would, and reads every write back through REST, a
# road the tools do not take:
#
#   defects[filed]                 create_defect files one entry, and it carries exactly `defect`,
#                                  `defect-status-open`, the severity and the component it was given
#   defects[counted-open]          list_defects counts it: one entry, one open, `no_status` 0, its row open
#   defects[vocabulary-read]       the same answer says whether its components are the project's own (DF-7.3): the
#                                  project was never analysed, so it says there is no vocabulary yet — or, if an
#                                  analysis got there first, names the leg's component as foreign; never that the
#                                  vocabulary could not be read, and never nothing
#   defects[fix-commit-named]      after one branch pass, list_defects has SEARCHED the leg's repository and found no
#                                  commit fixing the defect (the control: a search that read nothing finds nothing
#                                  too); after a commit `Fixes <short id>` on main, the same answer names that commit
#                                  for that defect (DF-7.5) — computed from git, the entry untouched
#   defects[moved-tags-kept]       update_defect to in-progress swaps the status tag and keeps every other tag
#                                  and the title
#   defects[fixed-needs-evidence]  update_defect to fixed with no evidence is refused naming the evidence, and
#                                  the status stays where it was
#   defects[statusless-refused]    store_knowledge of an entry tagged `defect` with no status is refused naming the
#                                  status tag, and REST finds no entry by its title
#   defects[status-title-refused]  store_knowledge of a defect with the whole tag set and a status bracket in its
#                                  title is refused naming the title, and REST finds no entry by its title
#   defects[literal-text-preserved]  store_knowledge keeps XML entity spellings in an ordinary note's title and body,
#                                     verified through the REST read
#
# The first is the control of the rest: create_defect writes through the same store road as store_knowledge, so a
# refusal under either status-validation marker concerns that entry. A marker whose subject was never
# filed is a WARN (not judged), so a broken create reddens one marker, not six.
#
# ## TO SEE IT RED
#
#   SMOKE_DEFECT_REGISTER_BREAK=<case> changes what the leg ASKS, never the product, so a product that is right
#   answers it the way the marker must call wrong — each case reddens its own marker and no other:
#
#     filed                 the severity sent is `critical`, outside the register's set: nothing is filed
#     counted-open          the register is read BEFORE the defect is filed
#     vocabulary-read       the vocabulary line is looked for in list_knowledge's answer, which carries none
#     fix-commit-named      the commit names the defect without the verb (`Touches <id>`), which nothing reads as a fix
#     moved-tags-kept       the status change also sends severity=major
#     fixed-needs-evidence  the move to fixed carries evidence
#     statusless-refused    the entry stored carries the whole tag set
#     status-title-refused  the title stored carries no status bracket
#     literal-text-preserved  the expected title is changed after the write
#
#   Live, the product's own: graph-service with `defect_tags_refusal` answering None for every write reddens
#   defects[statusless-refused] and defects[status-title-refused]; with `_title_problem` answering "" it reddens
#   defects[status-title-refused] alone; with `get_component_vocabulary` raising in mcp-server's gateway client it
#   reddens defects[vocabulary-read] alone; with orchestrator's `commits_fixing` answering no commit it reddens
#   defects[fix-commit-named] alone. Decoding the JSON title and body with `from_xml` on write reddens
#   defects[literal-text-preserved] (f00ba168). Offline, each marker is reddened by its own product mutation in
#   tests/unit/test_release_gate/test_the_defect_register_leg_sees_its_own_defect.py.
#
# ## Switches
#
#   SMOKE_DEFECT_REGISTER_LEG=0      the leg is a declared skip
#   SMOKE_DEFECT_REGISTER_BREAK      the knob above
#   SMOKE_DEFECT_FIX_HOST_PATH       an EMPTY directory under the install's /projects on the host, and the same
#   SMOKE_DEFECT_FIX_REPO_PATH       directory as the stand sees it — both set by `prepare_defect_fix_fixture` in
#                                    scripts/run-tests.sh. Unset, the project stands on SMOKE_REPO_PATH and
#                                    defects[fix-commit-named] is a declared skip
#   SMOKE_DEFECT_FIX_BUDGET          seconds for the branch pass (default 300)
#
# ## What it does NOT do
#
# The search for a similar open defect before filing reads the vector index, which a fresh project's one entry may
# not have reached yet — the leg files into an empty register and never asks for it. Drafts, other branches and the
# Knowledge page are not read. The fix commit is searched on the default branch only — the leg's MCP calls measure no
# branch — so a reader's own branch and base are held by the orchestrator's tests on a real repository
# (tests/unit/test_orchestrator/test_a_fix_commit_is_found_on_the_readers_line_only.py), not here. The rule on a defect's tags is graph-service's on every write road (DF-3.1); this leg
# reaches it through store_knowledge only, the other roads are held by the Neo4j tests of DF-3.1.
#
# Returns 0 ALWAYS, like every other leg: this file runs under the smoke's `set -euo pipefail`.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=scripts/internal/smoke-mcp-lib.sh
source "${BASH_SOURCE[0]%/*}/smoke-mcp-lib.sh"
# shellcheck source=scripts/internal/smoke-projects.sh
source "${BASH_SOURCE[0]%/*}/smoke-projects.sh"

DEFECT_REGISTER_COMPONENT="smoke_leg"
DEFECT_REGISTER_SLUG="smoke-leg"

# `_dr_field <expression> [arg]` — a value read off stdin, "" when it cannot be read. The expression sees the raw
# text as `t`, its JSON (when it is JSON) as `d`, the attributes of its first `<defects …>` element as `h`, its
# `<defect …>` rows as `rows`, and the optional argument as `arg`: a value from the run travels as data, never pasted
# into the expression's text.
_dr_field() {
  python3 -c '
import json, re, sys
t = sys.stdin.read()
arg = sys.argv[2] if len(sys.argv) > 2 else ""
try:
    d = json.loads(t)
except ValueError:
    d = {}
def attrs(s):
    return dict(re.findall(r"([a-z_]+)=\"([^\"]*)\"", s))
m = re.search(r"<defects ([^>]*)>", t)
h = attrs(m.group(1)) if m else {}
rows = [attrs(r) for r in re.findall(r"<defect ([^>]*)>", t)]
try:
    print(eval(sys.argv[1]))
except Exception:
    print("")' "$@" 2>/dev/null || true
}

_dr_fail() { # marker, sentence
  c red "  FAIL  $1 — $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - $1: $2"
}

_dr_pass() { # marker, sentence
  c green "  PASS  $1: $2"
  PASS=$((PASS + 1))
}

_dr_unjudged() { # marker
  warn "$1 not judged" "no defect was filed to judge it on (see defects[filed])"
}

# `_dr_call <tool> <json>` — one tool call on the running server, as the gate's own client makes it.
_dr_call() {
  smoke_mcp_call "$DR_URL" "$DR_TOKEN" "$DR_SESSION" "$1" "$2"
}

# `_dr_entry <fqn>` — the entry as REST reads it by identity: JSON, or "" when it cannot be read.
_dr_entry() {
  smoke_curl -s "$BASE/api/v1/projects/$DR_PROJECT/knowledge/$1" 2>/dev/null || true
}

_dr_list() {
  _dr_call list_defects "{\"project\":\"$DR_PROJECT\",\"status\":\"all\"}"
}

_dr_status_of() { # fqn — the entry's defect-status-* tags as REST reads them, comma-joined
  _dr_entry "$1" | _dr_field "','.join(x for x in d.get('tags', []) if x.startswith('defect-status-'))"
}

# Files the leg's defect; prints create_defect's answer.
_dr_file() {
  local severity="minor" body
  [ "$DR_BREAK" != "filed" ] || severity="critical"
  body=$(python3 -c '
import json, sys
print(json.dumps({"project": sys.argv[1], "title": sys.argv[2], "component": sys.argv[3], "severity": sys.argv[4],
                  "symptom": "the defect register smoke leg files, moves and counts this entry"}))' \
    "$DR_PROJECT" "$DR_TITLE" "$DEFECT_REGISTER_COMPONENT" "$severity")
  _dr_call create_defect "$body"
}

_dr_judge_filed() { # fqn, create_defect's answer
  local fqn="$1" answer="$2" entry tags title want
  if [ -z "$fqn" ]; then
    _dr_fail "defects[filed]" "create_defect filed nothing: ${answer:0:300}"
    return 0
  fi
  entry=$(_dr_entry "$fqn")
  tags=$(printf '%s' "$entry" | _dr_field "','.join(sorted(d.get('tags', [])))")
  title=$(printf '%s' "$entry" | _dr_field "d.get('title', '')")
  want="defect,defect-component-$DEFECT_REGISTER_SLUG,defect-severity-minor,defect-status-open"
  if [ "$tags" = "$want" ] && [ "$title" = "$DR_TITLE" ]; then
    _dr_pass "defects[filed]" "create_defect filed $fqn with exactly $want"
  else
    _dr_fail "defects[filed]" "the filed entry reads tags '${tags:-unreadable}' and title '${title:0:80}', not '$want' and '$DR_TITLE'"
  fi
}

_dr_judge_counted() { # fqn, the list_defects answer
  local fqn="$1" answer="$2" said
  said=$(printf '%s' "$answer" | _dr_field \
    "'%s/%s/%s/%s' % (h.get('total'), h.get('open'), h.get('no_status'), next((r.get('status') for r in rows if r.get('fqn') == arg), 'absent'))" \
    "$fqn")
  if [ "$said" = "1/1/0/open" ]; then
    _dr_pass "defects[counted-open]" "list_defects counts one entry, one open, no_status 0, and its row is open"
  else
    _dr_fail "defects[counted-open]" "list_defects answered total/open/no_status/row = '${said:-unreadable}', not 1/1/0/open: ${answer:0:200}"
  fi
}

_dr_judge_vocabulary() { # an answer that should carry list_defects' vocabulary line
  local said
  said=$(printf '%s' "$1" | _dr_field \
    "'unanalysed' if '<component_vocabulary analysed=\"false\">' in t else 'foreign' if re.search(r'<components_outside_vocabulary [^>]*>[^<]*\\b' + re.escape(arg) + r' \\(', t) else 'unread' if '<component_vocabulary read=\"false\">' in t else 'absent'" \
    "$DEFECT_REGISTER_SLUG")
  case "$said" in
    unanalysed) _dr_pass "defects[vocabulary-read]" "list_defects says the project has no component vocabulary yet, as a never-analysed project must" ;;
    foreign) _dr_pass "defects[vocabulary-read]" "list_defects read the project's vocabulary and names $DEFECT_REGISTER_SLUG as foreign to it" ;;
    *) _dr_fail "defects[vocabulary-read]" "list_defects' component vocabulary line reads '${said:-unreadable}', not 'no vocabulary yet' or '$DEFECT_REGISTER_SLUG' named foreign: ${1:0:300}" ;;
  esac
}

_dr_judge_moved() { # fqn
  local fqn="$1" body answer entry tags title want
  body="{\"fqn\":\"$fqn\",\"project\":\"$DR_PROJECT\",\"status\":\"in-progress\",\"note\":\"the smoke leg starts work on it\""
  [ "$DR_BREAK" != "moved-tags-kept" ] || body="$body,\"severity\":\"major\""
  answer=$(_dr_call update_defect "$body}")
  entry=$(_dr_entry "$fqn")
  tags=$(printf '%s' "$entry" | _dr_field "','.join(sorted(d.get('tags', [])))")
  title=$(printf '%s' "$entry" | _dr_field "d.get('title', '')")
  want="defect,defect-component-$DEFECT_REGISTER_SLUG,defect-severity-minor,defect-status-in-progress"
  if [ "$tags" = "$want" ] && [ "$title" = "$DR_TITLE" ]; then
    _dr_pass "defects[moved-tags-kept]" "update_defect moved it to in-progress and kept every other tag and the title"
  else
    _dr_fail "defects[moved-tags-kept]" "after the move to in-progress the entry reads tags '${tags:-unreadable}' and title '${title:0:80}', not '$want' (answer: ${answer:0:200})"
  fi
}

_dr_judge_evidence() { # fqn
  local fqn="$1" body answer before after
  before=$(_dr_status_of "$fqn")
  body="{\"fqn\":\"$fqn\",\"project\":\"$DR_PROJECT\",\"status\":\"fixed\""
  [ "$DR_BREAK" != "fixed-needs-evidence" ] \
    || body="$body,\"evidence\":\"the smoke leg's knob: a correct product accepts this\""
  answer=$(_dr_call update_defect "$body}")
  after=$(_dr_status_of "$fqn")
  if [[ "$answer" == *"<defect_error>"*"evidence"* ]] && [ -n "$before" ] && [ "$after" = "$before" ]; then
    _dr_pass "defects[fixed-needs-evidence]" "fixed without evidence was refused naming the evidence; the status stayed $after"
  else
    _dr_fail "defects[fixed-needs-evidence]" "fixed without evidence answered '${answer:0:200}', and the status went from '${before:-unreadable}' to '${after:-unreadable}'"
  fi
}

_dr_judge_literal_text() {
  local marker="defects[literal-text-preserved]" payload answer fqn entry
  local title="Smoke note $DR_TAG about &lt; and &amp;lt;" content='Literal: &lt; &gt; &quot; &amp; &#60;. Symbols: < > &.'
  payload="{\"project\":\"$DR_PROJECT\",\"type\":\"note\",\"title\":\"$title\",\"content\":\"$content\"}"
  answer=$(_dr_call store_knowledge "$payload")
  fqn=$(printf '%s' "$answer" | _dr_field "(re.search(r'<knowledge_stored fqn=\"([^\"]+)\"', t) or [None, ''])[1]")
  if [ -z "$fqn" ]; then
    _dr_fail "$marker" "store_knowledge did not return an entry: ${answer:0:200}"
    return
  fi
  [ "$DR_BREAK" != "literal-text-preserved" ] || title="$title changed"
  entry=$(_dr_entry "$fqn")
  if [ "$(printf '%s' "$entry" | _dr_field "str(d.get('title') == arg)" "$title")" = "True" ] &&
    [ "$(printf '%s' "$entry" | _dr_field "str(d.get('content') == arg)" "$content")" = "True" ]; then
    _dr_pass "$marker" "the title and body read back exactly as sent to MCP"
  else
    _dr_fail "$marker" "the title or body read through REST differs from the text sent to MCP"
  fi
}

_dr_judge_statusless() {
  local tags='["defect"]' word title body answer found
  [ "$DR_BREAK" != "statusless-refused" ] \
    || tags="[\"defect\",\"defect-status-open\",\"defect-severity-minor\",\"defect-component-$DEFECT_REGISTER_SLUG\"]"
  word="nostatus${DR_TAG//-/}"
  title="Defect: written with no status by the smoke leg $word"
  body="{\"project\":\"$DR_PROJECT\",\"type\":\"note\",\"title\":\"$title\",\"content\":\"A defect with no status must not be written.\",\"tags\":$tags}"
  answer=$(_dr_call store_knowledge "$body")
  # Read through REST by the title's own word, not through list_defects: a register that miscounts must not make
  # this marker red too, and an entry written under it would be found here whatever its tags.
  found=$(smoke_curl -s "$BASE/api/v1/projects/$DR_PROJECT/knowledge?name_match=$word&limit=5" 2>/dev/null \
    | _dr_field "str(d.get('total'))")
  if [[ "$answer" == *"<knowledge_error>"*"defect-status-"* ]] && [[ "$answer" != *"<knowledge_stored"* ]] \
    && [ "$found" = "0" ]; then
    _dr_pass "defects[statusless-refused]" "an entry tagged defect with no status was refused naming the status tag, and nothing by its title was written"
  else
    _dr_fail "defects[statusless-refused]" "store_knowledge of a defect with no status answered '${answer:0:200}', and the project holds '${found:-unreadable}' entries by its title, not 0"
  fi
}

_dr_judge_status_title() {
  local word title body answer found
  word="statustitle${DR_TAG//-/}"
  title="Defect: written with its status in the title by the smoke leg $word [fixed 2026-12-04]"
  [ "$DR_BREAK" != "status-title-refused" ] || title="Defect: written with no status in the title by the smoke leg $word"
  body="{\"project\":\"$DR_PROJECT\",\"type\":\"note\",\"title\":\"$title\",\"content\":\"A defect's title names no status.\","
  body="$body\"tags\":[\"defect\",\"defect-status-open\",\"defect-severity-minor\",\"defect-component-$DEFECT_REGISTER_SLUG\"]}"
  answer=$(_dr_call store_knowledge "$body")
  found=$(smoke_curl -s "$BASE/api/v1/projects/$DR_PROJECT/knowledge?name_match=$word&limit=5" 2>/dev/null \
    | _dr_field "str(d.get('total'))")
  if [[ "$answer" == *"<knowledge_error>"*"the title says a status"* ]] && [[ "$answer" != *"<knowledge_stored"* ]] \
    && [ "$found" = "0" ]; then
    _dr_pass "defects[status-title-refused]" "a defect whose title says its status was refused naming the title, and nothing by its title was written"
  else
    _dr_fail "defects[status-title-refused]" "store_knowledge of a defect with a status in its title answered '${answer:0:200}', and the project holds '${found:-unreadable}' entries by its title, not 0"
  fi
}

# `_dr_git <args…>` — git in the leg's repository, with an identity and a date of its own: the gate must not depend
# on, or write into, the git config of whoever runs it. Dated 2020 like 16zl's history: a line committed inside the
# activity window is "worked on", which on a project nobody analysed is work the leg has no use for.
_dr_git() {
  GIT_AUTHOR_DATE="2020-01-02T00:00:00Z" GIT_COMMITTER_DATE="2020-01-02T00:00:00Z" \
    git -C "$DR_FIX_HOST" -c user.email=smoke@ai-council.local -c "user.name=AI Council smoke" "$@"
}

# Each git step is one `&&` chain, so its status is the step's whether or not `set -e` holds where it is called.
_dr_build_repository() {
  git -c init.defaultBranch=main init -q "$DR_FIX_HOST" \
    && printf 'The defect register smoke leg builds this repository.\n' > "$DR_FIX_HOST/README.md" \
    && _dr_git add README.md && _dr_git commit -q -m "The defect register smoke leg's repository"
}

_dr_commit_fix() { # message
  printf '%s\n' "$1" >> "$DR_FIX_HOST/README.md" && _dr_git commit -q -am "$1"
}

# Prepares the leg's repository and says where its project stands: sets DR_REPO, and DR_FIX_SKIP or DR_FIX_REFUSED
# when defects[fix-commit-named] cannot be judged.
_dr_repository() {
  local out
  DR_REPO="$SMOKE_REPO_PATH" DR_FIX_SKIP="" DR_FIX_REFUSED=""
  DR_FIX_HOST="${SMOKE_DEFECT_FIX_HOST_PATH:-}"
  if [ -z "$DR_FIX_HOST" ] || [ -z "${SMOKE_DEFECT_FIX_REPO_PATH:-}" ]; then
    DR_FIX_SKIP="SMOKE_DEFECT_FIX_HOST_PATH is unset — no host-side /projects to build the leg's repository in"
  elif [ ! -d "$DR_FIX_HOST" ] || [ -n "$(ls -A "$DR_FIX_HOST" 2>/dev/null)" ]; then
    # Refused rather than cleared: a path from the environment that holds something may be anybody's.
    DR_FIX_REFUSED="$DR_FIX_HOST is not an empty directory, and the leg builds its repository only in one it was handed empty"
  elif out=$(_dr_build_repository 2>&1); then
    DR_REPO="$SMOKE_DEFECT_FIX_REPO_PATH"
  else
    DR_FIX_REFUSED="the leg's repository could not be built in $DR_FIX_HOST: ${out:0:200}"
  fi
  return 0
}

# `_dr_branch_pass` — one branch pass of the leg's project, followed until it ends or the budget passes. Prints ""
# when it ended and did not fail, otherwise the sentence that says what it was.
_dr_branch_pass() {
  local answer run_id="" named still deadline
  deadline=$(( $(date +%s) + ${SMOKE_DEFECT_FIX_BUDGET:-300} ))
  while :; do
    if [ -n "$run_id" ]; then
      answer=$(smoke_curl -s -X POST -H "Content-Type: application/json" -d "{\"follow_run_id\":\"$run_id\"}" \
        "$BASE/api/v1/projects/$DR_PROJECT/branches/sync" 2>/dev/null || echo "")
    else
      answer=$(smoke_curl -s -X POST "$BASE/api/v1/projects/$DR_PROJECT/branches/sync" 2>/dev/null || echo "")
    fi
    named=$(printf '%s' "$answer" | _dr_field "d.get('run_id') or ''")
    [ -z "$named" ] || run_id="$named"
    still=$(printf '%s' "$answer" | _dr_field "'yes' if d.get('still_running') else 'no'")
    [ "$still" = "yes" ] || break
    [ "$(date +%s)" -lt "$deadline" ] || break
    sleep "${SMOKE_DEFECT_FIX_POLL:-1}"
  done
  printf '%s' "$answer" | _dr_field "('the branch button answered something that is not a pass: ' + t[:200]) if not isinstance(d, dict) or 'still_running' not in d else ('the pass (run %s) did not end inside the budget' % d.get('run_id')) if d.get('still_running') else ('the pass (run %s) did not end well: %s' % (d.get('run_id'), d.get('failure') or d.get('errors') or d.get('refused'))) if d.get('failed') or d.get('errors') or d.get('refused') else ''"
}

# `_dr_fix_said <list_defects answer> <short id>` — "<found>|<searched>|named|unnamed" from its <fix_commits> block,
# "unread:<cause>" when the search did not run, "absent" when the answer carries no block.
_dr_fix_said() {
  printf '%s' "$1" | _dr_field \
    "(lambda m, u: ('unread:' + u.group(1)) if u else ('%s|%s|%s' % (m.group(1), m.group(2), 'named' if any(arg in c.split(',') for c in re.findall(r'<commit defects=\"([^\"]*)\"', t)) else 'unnamed')) if m else 'absent')(re.search(r'<fix_commits found=\"([0-9]+)\" searched=\"([^\"]*)\"', t), re.search(r'<fix_commits unread=\"([^\"]*)\"', t))" \
    "$2"
}

# `_dr_fix_judge_before <said>` — "" when the search read the leg's repository and found no fix for the defect,
# otherwise what it read: a search that read nothing finds nothing too, and its zero proves nothing.
_dr_fix_judge_before() {
  case "$1" in
    "0|nothing|"*) printf '%s' "$1" ;;
    "0|"*"|unnamed") ;;
    *) printf '%s' "${1:-unreadable}" ;;
  esac
}

_dr_judge_fix_commit() { # fqn
  local marker="defects[fix-commit-named]" id verdict before after out message
  if [ -n "$DR_FIX_SKIP" ]; then
    warn "$marker not judged" "$DR_FIX_SKIP; that list_defects names a commit fixing an open defect is UNVERIFIED"
    return 0
  fi
  if [ -n "$DR_FIX_REFUSED" ]; then
    _dr_fail "$marker" "$DR_FIX_REFUSED"
    return 0
  fi
  id="${1##*/}"
  id="${id:0:8}"
  verdict=$(_dr_branch_pass)
  if [ -n "$verdict" ]; then
    _dr_fail "$marker" "the branch pass that gives Council its view of the leg's repository: $verdict"
    return 0
  fi
  before=$(_dr_fix_judge_before "$(_dr_fix_said "$(_dr_list)" "$id")")
  if [ -n "$before" ]; then
    _dr_fail "$marker" "before the commit, list_defects' fix-commit search read '$before', not the leg's repository searched with nothing found — a later find would prove nothing"
    return 0
  fi
  message="Fixes $id: the defect register smoke leg's fix"
  [ "$DR_BREAK" != "fix-commit-named" ] || message="Touches $id: the defect register smoke leg's change"
  if ! out=$(_dr_commit_fix "$message" 2>&1); then
    _dr_fail "$marker" "the commit could not be made in $DR_FIX_HOST: ${out:0:200}"
    return 0
  fi
  after=$(_dr_fix_said "$(_dr_list)" "$id")
  case "$after" in
    "0|"* | unread:* | absent | "" | *"|unnamed")
      _dr_fail "$marker" "after the commit '$message' on main, list_defects' fix-commit search read '${after:-unreadable}', not a commit named for $id"
      ;;
    *) _dr_pass "$marker" "list_defects searched the leg's repository, found no fix before the commit, and named the commit 'Fixes $id' after it" ;;
  esac
  return 0
}

# Never returns non-zero, like every leg here: under `set -euo pipefail` a leg that did would end the whole gate.
defect_register_leg() {
  local tag name out code fqn="" filed="" listed="" vocabulary="" marker
  local markers="defects[counted-open] defects[vocabulary-read] defects[fix-commit-named] defects[moved-tags-kept]"
  markers="$markers defects[fixed-needs-evidence] defects[statusless-refused] defects[status-title-refused] defects[literal-text-preserved]"
  if [ "${SMOKE_DEFECT_REGISTER_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  defect register leg (SMOKE_DEFECT_REGISTER_LEG=0) — that the register counts defects and refuses one without a status is NOT verified on this run"
    return 0
  fi
  echo "--- 16zzm. Defects: the register counts what is open, takes no defect without a status or with one in its title, and names a fix commit ---"
  DR_URL="$(smoke_mcp_url)"
  DR_TOKEN="${TOKEN:-}"
  if [ -n "${SMOKE_TOKEN_FILE:-}" ] && [ -s "${SMOKE_TOKEN_FILE}" ]; then
    DR_TOKEN="$(cat "$SMOKE_TOKEN_FILE" 2>/dev/null || echo "")"
  fi
  if [ -z "$DR_URL" ] || [ -z "$DR_TOKEN" ] || [ -z "${SMOKE_REPO_PATH:-}" ]; then
    warn "defect register leg skipped" \
      "needs the MCP endpoint (${DR_URL:-none}), a token and SMOKE_REPO_PATH — the defect register is UNVERIFIED"
    return 0
  fi
  DR_BREAK="${SMOKE_DEFECT_REGISTER_BREAK:-}"
  if [ -n "$DR_BREAK" ]; then
    c yellow "        SMOKE_DEFECT_REGISTER_BREAK=$DR_BREAK — defects[$DR_BREAK] must FAIL and no other marker"
  fi

  tag="$(date +%s)-$$"
  DR_TAG="$tag"
  name="smoke-defects-$tag"
  DR_SESSION="smoke-defect-register-$tag"
  DR_TITLE="Defect: the register round trip of the smoke leg $tag — $DEFECT_REGISTER_SLUG"
  _dr_repository
  out=$(smoke_curl -s -w "\n%{http_code}" -X POST -H "Content-Type: application/json" \
    -d "{\"name\":\"$name\",\"repository_url\":\"$DR_REPO\",\"language\":\"python\"}" \
    "$BASE/api/v1/projects" 2>/dev/null || printf '\n000')
  code="${out##*$'\n'}"
  DR_PROJECT=$(printf '%s' "${out%$'\n'*}" | _dr_field "d.get('id') or ''")
  if [ "$code" != "201" ] || [ -z "$DR_PROJECT" ]; then
    warn "defect register leg: its project could not be created (HTTP $code)" "the defect register is NOT verified on this run"
    return 0
  fi
  smoke_own_project "$DR_PROJECT" "$name"

  [ "$DR_BREAK" != "counted-open" ] || listed=$(_dr_list)
  filed=$(_dr_file)
  fqn=$(printf '%s' "$filed" | _dr_field "(re.search(r'<knowledge_stored fqn=\"([^\"]+)\"', t) or [None, ''])[1]")
  _dr_judge_filed "$fqn" "$filed"
  if [ -z "$fqn" ]; then
    for marker in $markers; do _dr_unjudged "$marker"; done
    return 0
  fi
  [ "$DR_BREAK" = "counted-open" ] || listed=$(_dr_list)
  _dr_judge_counted "$fqn" "$listed"
  vocabulary="$listed"
  [ "$DR_BREAK" != "vocabulary-read" ] \
    || vocabulary=$(_dr_call list_knowledge "{\"project\":\"$DR_PROJECT\",\"tags\":\"defect\"}")
  _dr_judge_vocabulary "$vocabulary"
  # Keep the stores before the branch pass below: once the project's branches are known, a store from a writer whose
  # branch nobody measured — these calls measure none — is refused for that before the defect rule is asked.
  _dr_judge_statusless
  _dr_judge_status_title
  _dr_judge_literal_text
  # Before the move: the search asks about open and in-progress defects only, and a knob below may close this one.
  _dr_judge_fix_commit "$fqn"
  _dr_judge_moved "$fqn"
  _dr_judge_evidence "$fqn"
  return 0
}
