#!/usr/bin/env bash
# Section 16zk — a part of the graph schema that moved to the knowledge base still declares every
# property the code writes.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the PASS/FAIL/WARN
# counters this file increments. Run alone, it defines a function and exits 0 having asserted
# nothing (`knowledge/note/afeeda591aa64c2b963aa14f8da8bcd0`).
#
# ## Why it exists
#
# Owner's decision 2026-10-28 (`knowledge/decision/ceb708f348f744308b9dfbe42bdbeed7`): documents that
# are neither operations documentation nor a README move to the knowledge base as they are touched,
# and a test that read the moved part as a contract moves with it. The graph schema moved part by
# part, and on 2026-11-18 its file was deleted: the schema text is now the articles named by the
# index `knowledge/note/1149a495468347efa78da9a106d06e8a`. A label whose block moved out of those
# articles earlier leaves a pointer in them — `:Label — `, a Russian line saying the node's
# properties moved to the knowledge base, then `knowledge/<type>/<id>` — and this leg reads THAT entry on the stand, because the knowledge base is
# a running service, not a file in the checkout. The gate over the schema text itself
# (`tests/integration/test_graph_schema_documents_node_properties.py`) holds that a moved label names
# an entry and that this leg exists to read it.
#
# Both sides are DERIVED: the moved labels from the pointers in the schema articles (read off the
# stand through the index), the declared properties from the registry. Nothing here lists a label
# or a property.
#
# ## Markers
#
#   schema-entry[found]                    the entry each pointer names is readable in the project
#                                          that holds the schema (SMOKE_SCHEMA_PROJECT, default
#                                          ai_council) — CONTROL: without it a red below could be
#                                          "not found", not "not declared"
#   schema-entry[declares-every-property]  every property the registry declares for each moved label
#                                          stands in the entry's `:Label { … }` block as `  name:`
#
# Seen red offline: tests/unit/test_release_gate/test_the_schema_entry_leg_sees_a_property_the_entry_does_not_declare.py
# (an entry missing a property reddens exactly the second marker; an absent entry reddens the first).
#
# ## What it does not see
#
# - Whether a property's DESCRIPTION is true — the old unit test did not judge that either.
# - Labels whose block is still in the schema's own articles: the integration test judges those.
# - A stand without the schema project or its index: then the gate is RED, not skipped — the schema
#   the release rests on is not readable there, and a skip would read as "nothing moved".
#
# Switch: SMOKE_SCHEMA_ENTRY_LEG=0.

_SE_REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

# The index of the schema's articles (its TABLE names them, in the order of the old file).
_SE_INDEX="knowledge/note/1149a495468347efa78da9a106d06e8a"

# The schema text: the index's articles joined by a blank line, read from the stand. Prints nothing
# when the index cannot be read; an article that cannot be read is named on stderr-less line
# `UNREADABLE <fqn>` at the end instead of being skipped silently. Never fails. $1 = project id.
_se_text() {
  local project_id="$1" index_body="" addresses="" address="" body=""
  index_body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/knowledge/$_SE_INDEX" 2>/dev/null || echo "")
  addresses=$(echo "$index_body" | python3 -c '
import json, re, sys
index = sys.argv[1]
try:
    content = json.load(sys.stdin).get("content", "")
except ValueError:
    content = ""
seen = []
for line in content.splitlines():
    if line.lstrip().startswith("|"):
        for fqn in re.findall(r"knowledge/(?:note|decision|changelog|diagram)/[0-9a-f]{32}", line):
            if fqn != index and fqn not in seen:
                seen.append(fqn)
print(" ".join(seen))
' "$_SE_INDEX" 2>/dev/null || true)
  [ -n "$addresses" ] || return 0
  for address in $addresses; do
    body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/knowledge/$address" 2>/dev/null || echo "")
    echo "$body" | python3 -c '
import json, sys
try:
    content = json.load(sys.stdin).get("content", "")
except ValueError:
    content = ""
print(content if content else "UNREADABLE " + sys.argv[1])
print()
' "$address" 2>/dev/null || echo "UNREADABLE $address"
  done
}

# The moved labels and their entries, one `Label<TAB>knowledge/<type>/<id>` per line, read off the
# schema text on stdin. Never fails.
_se_moved() {
  python3 -c '
import re, sys
for label, fqn in re.findall(
    r"^:(\w+) — свойства узла перенесены в базу знаний[^\n]*\n\s*(knowledge/\w+/[0-9a-f]{32})", sys.stdin.read(), re.M,
):
    print(f"{label}\t{fqn}")
' 2>/dev/null || true
}

# The properties the registry declares for one label, space-separated; nothing when the registry
# cannot be read. Never fails. `uv run`, not bare python3: importing the export package pulls in the
# generated proto stubs, which only the workspace environment has — under bare python3 the registry
# read nothing, and the first version of this leg reported that as "the entry has no block".
_se_declared() {
  (cd "$_SE_REPO" && uv run --no-sync python - "$1") <<'PY' 2>/dev/null || true
import sys
from ai_council_shared.export.fields import NODE_FIELDS, Kind
if sys.argv[1] not in NODE_FIELDS:
    print("<undeclared>")  # the registry declares nothing for this label: nothing to compare
    sys.exit(0)
declared = {f.prop for f in NODE_FIELDS[sys.argv[1]] if f.kind is not Kind.EDGE}
declared.discard("fqn")
print(" ".join(sorted(p for p in declared if not p.startswith("_"))))
PY
}

# The labels the export registry declares, space-separated; nothing when it cannot be read. Never
# fails. Same `uv run` reason as above.
_se_registry_labels() {
  (cd "$_SE_REPO" && uv run --no-sync python -c '
from ai_council_shared.export.fields import NODE_FIELDS
print(" ".join(sorted(NODE_FIELDS)))
') 2>/dev/null || true
}

# The id of the project that holds the schema, by name; prints nothing when absent. Never fails.
_se_project() {
  smoke_curl -s "$BASE/api/v1/projects?all_companies=true" 2>/dev/null | python3 -c '
import json, sys
name = sys.argv[1]
data = json.load(sys.stdin)
rows = data.get("projects", data) if isinstance(data, dict) else data
print(next((p.get("id", "") for p in rows or [] if p.get("name") == name), ""))
' "${SMOKE_SCHEMA_PROJECT:-ai_council}" 2>/dev/null || true
}

schema_entry_leg() {
  local moved="" text="" project_id="" label="" fqn="" body="" missing="" declared="" all_found=1 all_declare=1
  local reasons=""

  # A declared skip, like every other leg's switch: a WARN here would count a choice as a degradation,
  # and every scenario that switches the leg off would read one warning more than the product gave.
  if [ "${SMOKE_SCHEMA_ENTRY_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  schema entry leg (SMOKE_SCHEMA_ENTRY_LEG=0) — the schema parts moved to the knowledge base are NOT checked against the code on this run"
    return 0
  fi

  echo ""
  echo "--- 16zk. Knowledge: a schema part moved to the knowledge base declares every property the code writes ---"

  project_id=$(_se_project)
  if [ -n "$project_id" ]; then
    text=$(_se_text "$project_id")
  fi
  if [ -z "$text" ] || echo "$text" | grep -q '^UNREADABLE '; then
    c red "  FAIL  schema-entry[found] the schema is not readable on the stand: $_SE_INDEX in project '${SMOKE_SCHEMA_PROJECT:-ai_council}' (${project_id:-not found})${text:+ — $(echo "$text" | grep '^UNREADABLE ' | tr '\n' ' ')}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - schema-entry[found]: the schema index $_SE_INDEX is not readable (or an article it names is not)"
    return 0
  fi

  moved=$(echo "$text" | _se_moved)
  # A registry label whose block never left the schema's own articles is judged against that text: it
  # was judged in the unit gate while the schema was a file, and the integration test that took the
  # job over is not part of the release gate. `<schema>` stands for "the joined articles".
  local moved_labels=""
  moved_labels=$'\n'"$(echo "$moved" | cut -f1)"$'\n'
  for label in $(_se_registry_labels); do
    case "$moved_labels" in
      *$'\n'"$label"$'\n'*) ;;
      *) moved="${moved:+$moved
}$label	<schema>" ;;
    esac
  done
  if [ -z "$moved" ]; then
    warn "no part of the graph schema has moved out of its articles to an entry of its own" \
      "nothing for this leg to read; the integration test judges every block in the schema's articles"
    return 0
  fi

  while IFS=$'\t' read -r label fqn; do
    [ -n "$label" ] || continue
    body=""
    if [ "$fqn" = "<schema>" ]; then
      body=$(echo "$text" | python3 -c 'import json, sys; print(json.dumps({"content": sys.stdin.read()}))')
    elif [ -n "$project_id" ]; then
      body=$(smoke_curl -s "$BASE/api/v1/projects/$project_id/knowledge/$fqn" 2>/dev/null || echo "")
    fi
    if ! echo "$body" | python3 -c 'import json, sys; sys.exit(0 if json.load(sys.stdin).get("content") else 1)' 2>/dev/null; then
      all_found=0
      reasons="${reasons} :$label → $fqn not readable in project '${SMOKE_SCHEMA_PROJECT:-ai_council}' (${project_id:-not found});"
      continue
    fi
    declared=$(_se_declared "$label")
    # A moved label the export registry does not declare (`:Branch`) has no property list to hold
    # its block to: finding its entry is all this leg can say about it.
    [ "$declared" = "<undeclared>" ] && continue
    if [ -z "$declared" ]; then
      all_declare=0
      reasons="${reasons} :$label — the export registry (NODE_FIELDS) could not be read, so nothing was compared;"
      continue
    fi
    missing=$(echo "$body" | python3 -c '
import json, re, sys
label, declared = sys.argv[1], sys.argv[2].split()
content = json.load(sys.stdin).get("content", "")
start = content.find(f"\n:{label} {{\n")
end = content.find("\n}", start) if start >= 0 else -1
block = content[start:end] if end >= 0 else ""
documented = set(re.findall(r"^\s{2}(\w+):", block, re.M))
print(" ".join(p for p in declared if p not in documented) if block else f"<the entry has no :{label} {{ … }} block>")
' "$label" "$declared" 2>/dev/null || echo "<unreadable>")
    if [ -n "$missing" ]; then
      all_declare=0
      reasons="${reasons} :$label ($fqn) lacks: $missing;"
    fi
  done <<< "$moved"

  if [ "$all_found" = "1" ]; then
    c green "  PASS  schema-entry[found] every moved schema part is readable on the stand"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  schema-entry[found] a moved schema part is not readable:$reasons"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - schema-entry[found]:$reasons"
    return 0
  fi
  if [ "$all_declare" = "1" ]; then
    c green "  PASS  schema-entry[declares-every-property] every property the registry declares stands in its moved block"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  schema-entry[declares-every-property]$reasons"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - schema-entry[declares-every-property]:$reasons"
  fi
  return 0
}
