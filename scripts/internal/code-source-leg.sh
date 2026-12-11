# shellcheck shell=bash
# Gate leg 13b — the Code screen shows the source of what a person opens: a file whole, from its first
# line, and a method as its own lines.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## What this exists to catch
#
# 2026-11-19: every file opened on the Code screen arrived without its source — the panel simply had
# no "Source" card — while functions still showed theirs. graph-service gave a file its start line
# only when the file's path had to come from its FQN; `declared_in` began naming every analysed file's
# own path, so that branch stopped running, and the gateway, which reads source only from a known
# start, asked parser-service for nothing. Every test was green — the gateway's own was handed a
# graph payload written for it — and the owner found it by opening a file.
#
# ## Markers — neither judgement reads the other, so a mutation reddens exactly one
#
#   code-source[file-whole]    the analysed fixture's `inventory/models.py`, asked for as the screen
#                              asks (`entity-context`, no line cap), arrives as the file on disk is:
#                              every line, from the first, not reported cut
#   code-source[method-body]   `Item.needs_restock`, reached as a person clicks to it (the file's
#                              children, then the class's) and asked for the same way, arrives as its
#                              own lines: they open with its `def` and stand in that file as on disk
#   code-source[says-why]      the same file, moved aside on this host for one question and put
#                              back, arrives with no source AND a reason (`source_unavailable_reason`)
#                              — a missing "Source" card is never how a failure looks again
#
# The known answer is the tree the smoke analysed, read on this host (SMOKE_REPO_HOST_PATH) at the
# moment of asking — parser-service reads the same file then. The method is not looked up through
# search: on a stand holding a million functions a `label=Function` search took 40 s (2026-11-19).
#
# Each marker is reddened offline, against a stand-in gateway, in
# tests/unit/test_release_gate/test_the_code_source_leg_sees_a_file_without_its_source.py.
# Seen red live on 2026-11-19, each against the stand before its fix: file-whole FAIL with
# method-body PASS (graph-service without `_place_a_file`); says-why FAIL with the other two PASS
# (parser-service answering an empty success for a missing file, the gateway passing no reason).
#
# ## What it does not see
#
# - The screen: whether `EntityDetailPanel` draws what arrives. This is the answer the panel reads.
# - Other languages and node kinds (a class, a Rust file, a directory): one Python file, one method.
# - A repository the operator named (SMOKE_REPO_PATH): the known answer is the carried fixture; without
#   its tree on this host the leg says so and judges nothing.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

CODE_SOURCE_FILE="inventory/models.py"
CODE_SOURCE_CLASS="Item"
CODE_SOURCE_METHOD="needs_restock"

_cs_pass() { c green "  PASS  $1"; PASS=$((PASS + 1)); }

_cs_fail() {
  c red "  FAIL  $1"
  c red "        $2"
  FAIL=$((FAIL + 1))
  ERRORS="${ERRORS}\n  - code-source: $2"
}

# The fqn of the File whose path ends with `/<path>`, found as the screen's search finds it; nothing
# when none does. The answer stays in `<tmp>/search.json` for the warning that names it.
_cs_find_file() {
  local project="$1" path="$2" tmp="$3"
  smoke_curl -s --max-time 90 -G "$BASE/api/v1/projects/$project/search" \
    --data-urlencode "q=${path##*/}" --data-urlencode "label=File" --data-urlencode "limit=50" \
    > "$tmp/search.json" 2>/dev/null || true
  python3 - "$tmp/search.json" "/$path" <<'PY' 2>/dev/null || true
import json, sys
answer, suffix = sys.argv[1:3]
for row in json.load(open(answer, encoding="utf-8")).get("results") or []:
    if str(row.get("fqn") or "").endswith(suffix):
        print(row["fqn"])
        break
PY
  return 0
}

# The fqn of the child named `name` in an entity-context answer — the row the panel lists under
# "Children" and a person clicks; nothing when there is none.
_cs_child() {
  python3 - "$1" "$2" <<'PY' 2>/dev/null || true
import json, sys
answer, name = sys.argv[1:3]
for row in json.load(open(answer, encoding="utf-8")).get("children") or []:
    if row.get("name") == name:
        print(row["fqn"])
        break
PY
  return 0
}

# What the Code screen is answered for `fqn`, written to `out`.
_cs_open() {
  local project="$1" fqn="$2" out="$3" path
  path=$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$fqn" \
    2>/dev/null || echo "")
  smoke_curl -s --max-time 60 "$BASE/api/v1/projects/$project/entity-context/$path" > "$out" 2>/dev/null || true
  return 0
}

# Prints "ok", or the sentence saying how what arrived differs from the file on disk. A method is
# judged as the lines that open with `def <name>`.
_cs_judge() {
  local mode="$1" answer="$2" disk="$3" name="${4:-}"
  python3 - "$mode" "$answer" "$disk" "$name" <<'PY' 2>/dev/null || echo "the answer could not be read: $(head -c 160 "$answer" 2>/dev/null)"
import json, sys
mode, answer, disk, name = sys.argv[1:5]
body = json.load(open(answer, encoding="utf-8"))
text = open(disk, encoding="utf-8").read().rstrip("\n")
source = (body.get("source_snippet") or "").rstrip("\n")
entity = body.get("entity") or {}
where = f"entity file_path={entity.get('file_path')!r} start_line={entity.get('start_line')!r}"
if not source:
    print(f"no source arrived (source_snippet {body.get('source_snippet')!r}; {where})")
elif mode == "file" and source != text:
    got = source.splitlines()
    print(f"the source is not the file: {len(got)} line(s) arrived, the file has "
          f"{len(text.splitlines())}; the first arrived line is {got[0]!r} ({where})")
elif mode == "file" and body.get("source_truncated"):
    print(f"the whole file arrived but was reported cut ({where})")
elif mode == "method" and not source.lstrip().startswith(f"def {name}("):
    print(f"the source does not open with the method: {source.splitlines()[0]!r} ({where})")
elif mode == "method" and source not in text:
    print(f"the method's lines do not stand in the file as they are on disk ({where})")
else:
    print("ok")
PY
  return 0
}

code_source_leg() {
  local project="$1" tree="${SMOKE_REPO_HOST_PATH:-}" tmp file_fqn class_fqn method_fqn verdict
  if [ "${SMOKE_CODE_SOURCE_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  code-source leg (SMOKE_CODE_SOURCE_LEG=0) — the Code screen's source is NOT verified"
    return 0
  fi
  if [ -z "$project" ]; then
    warn "no analysed project for the code-source leg" \
      "section 13 did not reach COMPLETED; the Code screen's source is UNVERIFIED"
    return 0
  fi
  if [ -z "$tree" ] || [ ! -f "$tree/$CODE_SOURCE_FILE" ]; then
    warn "the analysed tree is not the carried fixture, or this host cannot read it" \
      "no $CODE_SOURCE_FILE under SMOKE_REPO_HOST_PATH='$tree' to compare with; the Code screen's source is UNVERIFIED"
    return 0
  fi
  tmp=$(mktemp -d)

  file_fqn=$(_cs_find_file "$project" "$CODE_SOURCE_FILE" "$tmp")
  if [ -z "$file_fqn" ]; then
    warn "code-source: the analysed project holds no File $CODE_SOURCE_FILE" \
      "search answered: $(head -c 160 "$tmp/search.json" 2>/dev/null); the Code screen's source is UNVERIFIED"
    rm -rf "$tmp"
    return 0
  fi
  _cs_open "$project" "$file_fqn" "$tmp/file.json"
  verdict=$(_cs_judge file "$tmp/file.json" "$tree/$CODE_SOURCE_FILE")
  if [ "$verdict" = "ok" ]; then
    _cs_pass "code-source[file-whole]: $CODE_SOURCE_FILE arrives whole, from its first line"
  else
    _cs_fail "code-source[file-whole]: $CODE_SOURCE_FILE does not arrive as the file" "$verdict"
  fi

  # Down to the method the way a person clicks to it: the file's children, then the class's.
  class_fqn=$(_cs_child "$tmp/file.json" "$CODE_SOURCE_CLASS")
  method_fqn=""
  if [ -n "$class_fqn" ]; then
    _cs_open "$project" "$class_fqn" "$tmp/class.json"
    method_fqn=$(_cs_child "$tmp/class.json" "$CODE_SOURCE_METHOD")
  fi
  if [ -z "$method_fqn" ]; then
    warn "code-source: no $CODE_SOURCE_CLASS.$CODE_SOURCE_METHOD among the children the panel lists" \
      "the class: ${class_fqn:-none among the children of the file}; code-source[method-body] is UNVERIFIED"
  else
    _cs_open "$project" "$method_fqn" "$tmp/method.json"
    verdict=$(_cs_judge method "$tmp/method.json" "$tree/$CODE_SOURCE_FILE" "$CODE_SOURCE_METHOD")
    if [ "$verdict" = "ok" ]; then
      _cs_pass "code-source[method-body]: $CODE_SOURCE_CLASS.$CODE_SOURCE_METHOD arrives as its own lines"
    else
      _cs_fail "code-source[method-body]: $CODE_SOURCE_CLASS.$CODE_SOURCE_METHOD does not arrive as its lines" "$verdict"
    fi
  fi

  _cs_says_why "$project" "$file_fqn" "$tree" "$tmp"
  rm -rf "$tmp"
  return 0
}

# The file moved aside on this host for one question and put back at once: the screen must say why
# there is no source rather than draw nothing. The services read the tree through a read-only mount
# of this same directory, so they see the move.
_cs_says_why() {
  local project="$1" fqn="$2" tree="$3" tmp="$4" aside verdict
  aside="$tree/$CODE_SOURCE_FILE.13b-aside"
  cp "$tree/$CODE_SOURCE_FILE" "$tmp/original" 2>/dev/null || true
  if ! mv "$tree/$CODE_SOURCE_FILE" "$aside" 2>/dev/null; then
    warn "code-source: could not move $CODE_SOURCE_FILE aside on this host" \
      "code-source[says-why] is UNVERIFIED"
    return 0
  fi
  _cs_open "$project" "$fqn" "$tmp/gone.json"
  if ! mv "$aside" "$tree/$CODE_SOURCE_FILE" 2>/dev/null || ! cmp -s "$tmp/original" "$tree/$CODE_SOURCE_FILE"; then
    _cs_fail "code-source: $CODE_SOURCE_FILE was not put back as it was" \
      "it may still be at $aside — every leg after this one reads that file"
  fi
  verdict=$(python3 - "$tmp/gone.json" <<'PY' 2>/dev/null || echo "the answer could not be read: $(head -c 160 "$tmp/gone.json" 2>/dev/null)"
import json, sys
body = json.load(open(sys.argv[1], encoding="utf-8"))
reason = body.get("source_unavailable_reason")
if body.get("source_snippet"):
    print("source arrived for a file that was not on disk")
elif not reason:
    print(f"no source and no reason: source_unavailable_reason is {reason!r} — the screen draws nothing")
else:
    print("ok")
PY
)
  if [ "$verdict" = "ok" ]; then
    _cs_pass "code-source[says-why]: a file gone from disk is shown with the reason, not as nothing"
  else
    _cs_fail "code-source[says-why]: a file gone from disk does not say why it has no source" "$verdict"
  fi
  return 0
}
