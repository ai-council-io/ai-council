# shellcheck shell=bash
# What the smoke's agent legs share (16zq Codex, 16zr Qwen Code): turning the judge's verdict for one
# promise into its PASS or FAIL line. Each leg's driver (scripts/internal/<agent>_leg.py judge)
# prints one JSON object: a key per promise, "ok" or the reason it failed.

# assert_leg_verdict LABEL KEY VERDICTS — PASS when the judge said "ok" for KEY, FAIL with its reason.
assert_leg_verdict() {
  local label="$1" key="$2" verdicts="$3" verdict
  verdict=$(KEY="$key" python3 -c 'import json,os,sys; print(json.load(sys.stdin).get(os.environ["KEY"], "not judged"))' \
    <<<"$verdicts" 2>/dev/null || echo "the verdicts could not be read")
  if [ "$verdict" = "ok" ]; then
    c green "  PASS  $label"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  $label — $verdict"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - ${label%% *}: $verdict"
  fi
  return 0
}

# assert_leg_verdict_on_project LABEL KEY VERDICTS — the same, for a promise that needs the smoke's
# analysed project: where the smoke gave none, the judge says "not verified: <why>", and that is a
# WARN naming the marker, not a PASS.
assert_leg_verdict_on_project() {
  local verdict
  verdict=$(KEY="$2" python3 -c 'import json,os,sys; print(json.load(sys.stdin).get(os.environ["KEY"], ""))' \
    <<<"$3" 2>/dev/null || echo "")
  if [[ "$verdict" == "not verified:"* ]]; then
    warn "${1%% *} has no analysed project to read" "${verdict#not verified: } — ${1%% *} is NOT verified"
    return 0
  fi
  assert_leg_verdict "$1" "$2" "$3"
}
