#!/usr/bin/env bash
# Section 16p — the install one-liner (Profile → API Keys) is a promise a person
# STARTS on a remote machine and expects to FINISH, and until 2026-09-14 nothing
# in this repository ever ran it against a served Council: the installer's own
# tests build the archive from the checkout and serve it from a test process,
# so they prove the script and say nothing about the CHANNEL — nginx serving
# `/install-hooks.sh` and `/agent/ai-council-hooks.tar.gz`, the digest beside
# it that the self-update compares, and the archive actually containing the hooks
# the installer registers.
#
# WHAT THIS LEG ASSERTS, in the order a remote install experiences it:
#
#     channel-served          both artefacts answer 200 from the UI origin
#     windows-loader-served   `/install-hooks.ps1` answers 200 and is this tree's (HK-D16)
#     digest-advertised       `/agent/…sha256` names THIS archive — the trigger
#                             the self-update acts on; a stale digest means every
#                             remote install re-runs the installer for nothing,
#                             or never
#     manifest-recorded       a first install writes the per-file manifest and the
#                             packaged defaults the NEXT update judges edits by
#     program-runs            that install put THIS machine's build of the hook program
#                             (council-hooks/, HK-2) in place from the archive's builds,
#                             recorded which, and the build answers `version`
#     agents-named            that install named the agents it found on the machine, read from
#                             the registry the program carries (`council-hooks agents --found`,
#                             HK-7.1), and what it put into each — Claude Code among them, since
#                             the install itself made its directory
#     user-config-survives    a key the user changed — one that was never on the
#                             old whitelist — is still theirs after an update
#     user-edit-kept-and-named  a hook the user edited is replaced (the archive
#                             is the source of truth for code), a copy is kept,
#                             and the notice names the file
#     notice-reaches-the-prompt  the update-notice hook the install registered (on the hook
#                             program since HK-2 step 4, naming its agent `--agent claude-code`
#                             since HK-7.7, as `command` + `args` with no shell since HK-D7)
#                             prints that notice on the next prompt and consumes it, run as
#                             Claude Code runs that form: the program itself, no `sh -c`
#     bridge-keeps-the-install-current  a computer with Claude Desktop alone (no hooks of
#                             Council's) has its install checked against Council when Desktop
#                             starts the MCP bridge the install registered (HK-D21)
#     uninstall-takes-only-its-own  `install-hooks.sh --uninstall` takes the registrations, the
#                             MCP server, the skill and the tree out, and a hook of the person's
#                             own stays (HK-7.2); the hooks root keeps only the person's edited
#                             copies, and settings.json no `env` block the install left empty
#     wiring[installed]       what an installation does for the service user that runs the
#                             host processes, against this stand: its helper
#                             (scripts/claude_wiring.py) mints a key on the real route,
#                             the real installer registers it, and the real gateway
#                             and /mcp judge the result
#     wiring[restored]        with a registration removed the same check says so, and
#                             running the installer again, which is what an upgrade
#                             does, brings it back
#     renders-through-the-origin  the prompt hook that install put in place gets the
#                             project's rules from mcp-server through the origin, at the
#                             endpoint the installer wrote into the hooks' env (HK-1.2):
#                             the road every rendering hook of a remote machine takes
#
# Two installs into a throwaway HOME, the user's edits made between them. The
# operator's own ~/.claude is never touched: HOME is the temp dir for every call,
# and CLAUDE_CONFIG_DIR — which outranks HOME for Claude Code — is unset for both
# installs (until 2026-09-23 it passed through).
#
# DECLARED SKIP, and why it is not biased: the served installer and the copy of
# it INSIDE the archive must be the same file. On a dev stand BOTH are bind-mounted
# by docker-compose.override.yml, from two different sources: the installer from
# the tree (scripts/install-hooks.sh), the archive from infrastructure/agent-artifacts,
# which holds whatever the agent-files service or stage-agent-files.sh last PUBLISHED and
# hides the archive baked into the ui image. So the two disagree after any edit of
# the installer until the archive is republished — and then this leg would be
# reporting the stand's skew as the product's defect. The skip condition is a
# property of the STAND, not of the mechanism under test, which is what keeps it
# honest; in the release flow it cannot fire: the gate rebuilds the whole stand
# from the tree (`up -d --build`, agent-files included when the override is in
# use, and ui waits for it), so both copies come from the same tree.
# The warning compares both copies with the tree and names the stale one, because
# the remedy differs by side (republish the archive / recreate ui); it used to say
# "rebuild the ui image" for every case, which reaches neither mount (2026-09-23).
#
# WHAT THIS LEG DOES NOT SEE: the two copies can AGREE with each other and both be
# older than the tree — a stand not rebuilt since the installer was edited. Then
# the leg passes on the installer the stand serves, not on this tree's; the
# release flow rebuilds the stand from the tree first, so there it cannot happen.
#
# HOW EACH ASSERTION IS MADE RED (gate arms in
# tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py):
#
#     channel-served             the archive route answers 404
#     windows-loader-served      the origin serves another install-hooks.ps1
#     digest-advertised          the digest route lies
#     manifest-recorded          the served installer empties the manifest `install tree` wrote
#     user-config-survives       the served installer drops the user's config.json before the update
#     user-edit-kept-and-named   the served installer drops the manifest before the update, so
#                                `install tree` preserves nothing
#     notice-reaches-the-prompt  this machine's build in the archive carries no update-notice;
#                                the installer registers the program as a shell line
#     wiring[installed]          the gateway refuses the key; /mcp does not answer
#     wiring[restored]           the installer, run again, changes nothing
#     renders-through-the-origin the installer writes no AI_COUNCIL_MCP_URL into the hooks'
#                                env; the origin does not proxy /mcp/hooks/
#
# WHAT renders-through-the-origin DOES NOT SEE: it drives one hook (`council-hooks project-conventions`,
# as the installer registered it) and two of the routes (project, project-rules). That every route a hook calls is served and
# proxied is held by tests/unit/test_mcp_server/test_every_hook_route_is_served_and_proxied.py;
# the Stop hook's checklist and the Read hook's file context are not run here.
#
# Switch: SMOKE_HOOKS_INSTALL_LEG=0. Origin: SMOKE_UI_URL (default http://localhost —
# the artefacts are served by the UI's nginx, not by the gateway).

# The sha256 of a file, or nothing when it cannot be read — the callers compare
# digests, and an empty one must never equal a real one.
_hooks_sha256() {
  python3 -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" \
    "$1" 2>/dev/null || true
}

# One run of the installer into HOME=<home>, with the key the way an installation hands it over. The
# operator's own settings are out of reach for the reasons the first install below gives.
_hooks_wiring_install() {
  local work="$1" ui="$2" installer="$3" home="$4" key="$5"
  (cd "$work" && env -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
    HOME="$home" AI_COUNCIL_URL="$ui" AI_COUNCIL_API_TOKEN="$key" bash "$installer" >>"$work/wiring.log" 2>&1)
}

# Revoke what `ensure-key` minted, by the prefix of the key it printed: the name alone could also
# match a key somebody made by hand. Reports only what could not be reclaimed.
_hooks_wiring_revoke() {
  local ui="$1" key="$2" home="${3:-}" key_id="" machine=""
  [ -n "$key" ] || return 0
  # An install with a key reports its computer (HK-D11); the leg's wired one is forgotten with its key.
  machine=$(cat "$home/.claude/hooks/.ai-council-machine-id" 2>/dev/null || echo "")
  [ -n "$machine" ] && curl -s -o /dev/null --max-time 10 -X DELETE -H "Authorization: Bearer $key" \
    "$ui/api/v1/profile/machines/$machine" || true
  key_id=$(smoke_curl -s "$ui/api/v1/profile/api-keys" | HOOKS_KEY="$key" python3 -c '
import json, os, sys
key = os.environ["HOOKS_KEY"]
for row in json.load(sys.stdin).get("keys") or []:
    prefix = row.get("key_prefix") or ""
    if prefix and key.startswith(prefix):
        print(row["id"])
        break
' 2>/dev/null || echo "")
  if [ -z "$key_id" ]; then
    warn "the key the wiring check minted is not in the listing" "remove it by hand in Profile > API Keys"
    return 0
  fi
  smoke_note_reclaim "API key $key_id" "$(smoke_curl -s -o /dev/null -w '%{http_code}' \
    -X DELETE "$ui/api/v1/profile/api-keys/$key_id" || echo 000)"
  return 0
}

# hooks-install[renders-through-the-origin]. Since HK-1.2 what the hooks say is rendered by mcp-server
# under `<MCP endpoint>/hooks/`, and a remote machine reaches it only through the origin it installed
# from: at the endpoint the installer wrote into the hooks' env, through nginx's `/mcp/hooks/`
# location. The installed prompt hook runs with exactly that env — the operator's AI_COUNCIL_* and
# CLAUDE_* left out — from a directory named after the smoke's project, so the project is found
# through the origin too. The packaged `mcp_url` is pointed at a dead port first: on this host the
# packaged `localhost:8090` answers, and a hook that ignored the installer would pass without it.
_hooks_render_through_origin() {
  local work="$1" ui="$2" home="$3" project="$4" facts=""
  if [ -z "$project" ]; then
    warn "the hooks install leg was named no project" \
      "that a hook the one-liner installed renders through the origin is NOT verified on this run"
    return 0
  fi
  facts=$(UI="$ui" python3 - "$home" "$work/$project" "$work/render-state" <<'PY' 2>"$work/render.err" || echo "{}"
import json, os, subprocess, sys
home, cwd, state = sys.argv[1:4]
pkg = os.path.join(home, ".claude", "hooks", "ai-council-conventions")
os.makedirs(cwd, exist_ok=True)
os.makedirs(state, exist_ok=True)
with open(os.path.join(home, ".claude", "settings.json"), encoding="utf-8") as fh:
    settings = json.load(fh)
written = settings.get("env") or {}
# The prompt hook as the installer registered it, run as Claude Code runs it: `command` + `args`
# without a shell (HK-D7), a registration with no `args` through `sh -c`.
registered = [
    [h["command"], *h["args"]] if h.get("args") else ["sh", "-c", h["command"]]
    for group in (settings.get("hooks") or {}).get("UserPromptSubmit", [])
    for h in group.get("hooks", [])
    if "project-conventions" in " ".join([h.get("command", ""), *h.get("args", [])])
]
config_path = os.path.join(pkg, "config.json")
with open(config_path, encoding="utf-8") as fh:
    config = json.load(fh)
config["mcp_url"] = "http://127.0.0.1:9/mcp"
with open(config_path, "w", encoding="utf-8") as fh:
    json.dump(config, fh, indent=2)
env = {k: v for k, v in os.environ.items() if not k.startswith(("AI_COUNCIL_", "CLAUDE_"))}
env.update({k: str(v) for k, v in written.items()})
env.update({
    "HOME": home, "CLAUDE_PROJECT_DIR": cwd, "AI_COUNCIL_STATE_ROOT": state,
    "AI_COUNCIL_HOOK_LOG_FILE": os.path.join(state, "hooks.log"), "AI_COUNCIL_TELEMETRY_ENABLED": "false",
})
payload = {"hook_event_name": "UserPromptSubmit", "session_id": "smoke-hooks-render", "cwd": cwd, "prompt": "smoke"}
said = "the installer registered no project-conventions hook on UserPromptSubmit"
if registered:
    run = subprocess.run(
        registered[0], input=json.dumps(payload),
        capture_output=True, text=True, cwd=cwd, env=env, timeout=60, check=False,
    )
    said = run.stdout.strip()[:300]
print(json.dumps({
    "endpoint": written.get("AI_COUNCIL_MCP_URL", ""),
    "origin_endpoint": os.environ["UI"].rstrip("/") + "/mcp",
    "rules": "Project rules:" in said,
    "said": said,
}))
PY
)
  assert_json "hooks-install[renders-through-the-origin] a hook the one-liner installed gets the project's rules through the origin, at the endpoint the installer wrote" \
    "d.get('endpoint')==d.get('origin_endpoint') and d.get('rules') is True" "True" "$facts"
  return 0
}

# wiring[installed], wiring[restored]. The helper and the installer are the product's; the session is
# the smoke's administrator, where an installation takes the platform administrator's from the stack.
_hooks_wiring() {
  local work="$1" ui="$2" installer="$3" project="${4:-}"
  local home="$work/wired" helper="$SCRIPT_DIR/../claude_wiring.py" key="" problems="" rc=0 noticed="" restored=""
  # A machine with Claude Code: the installer installs only into agents it finds (HK-7.2), and the
  # leg must not depend on whether the gate host has `claude` on PATH.
  mkdir -p "$home/.claude"
  key=$(AIC_SESSION_TOKEN="$TOKEN" python3 "$helper" ensure-key --home "$home" --council "$ui" --ready-timeout 30 \
    2>"$work/wiring-key.log") || key=""
  if [ -n "$key" ]; then
    _hooks_wiring_install "$work" "$ui" "$installer" "$home" "$key" || true
    problems=$(python3 "$helper" check-service --home "$home" --council "$ui" 2>&1) || rc=$?
  else
    rc=1
    problems="no key: $(tail -n 1 "$work/wiring-key.log" 2>/dev/null)"
  fi
  assert_json "wiring[installed] the service user's hooks and MCP pass the check the gateway and /mcp answer" \
    "d['problems']" "" "$(PROBLEMS="$problems" python3 -c 'import json,os; print(json.dumps({"problems": os.environ["PROBLEMS"]}))')"
  if [ "$rc" -ne 0 ]; then
    c yellow "  wiring[restored] and hooks-install[renders-through-the-origin] were NOT judged: wiring[installed] did not hold"
    _hooks_wiring_revoke "$ui" "$key" "$home"
    return 0
  fi
  # Here, and not after the first install: only this install was handed a key, so only its hooks
  # carry a credential the routes accept.
  _hooks_render_through_origin "$work" "$ui" "$home" "$project"

  python3 - "$home/.claude/settings.json" <<'PY' 2>/dev/null || true
import json, sys
path = sys.argv[1]
doc = json.load(open(path, encoding="utf-8"))
doc["hooks"].pop("PreToolUse", None)
json.dump(doc, open(path, "w", encoding="utf-8"))
PY
  problems=$(python3 "$helper" check-service --home "$home" --council "$ui" 2>&1) || true
  # The context hook runs on the program since HK-3.2; the check names it by its registration.
  case "$problems" in *"council-hooks context is not registered"*) noticed="True" ;; *) noticed="False" ;; esac
  _hooks_wiring_install "$work" "$ui" "$installer" "$home" "$key" || true
  problems=$(python3 "$helper" check-service --home "$home" --council "$ui" 2>&1) && restored="True" || restored="False"
  assert_json "wiring[restored] a removed registration is named, and running the installer again brings it back" \
    "d['noticed'] and d['restored']" "True" \
    "$(NOTICED="$noticed" RESTORED="$restored" python3 -c 'import json,os; print(json.dumps({"noticed": os.environ["NOTICED"] == "True", "restored": os.environ["RESTORED"] == "True"}))')"
  _hooks_wiring_revoke "$ui" "$key" "$home"
  return 0
}

# hooks-install[program-trouble-is-said] (HK-7.4, HK-D8, HK-3.5): a machine whose `uname -m` names a
# platform no build is for is REFUSED in words — the reason named, nothing of Council written — and
# on this machine the SessionStart hook the install registered (`council-hooks … install-status`)
# answers with nothing about the hook program. Red when the installer installs without the program,
# or does not register the hook
# (tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py).
_hooks_program_trouble_is_said() {
  local work="$1" ui="$2" installer="$3" home="$4"
  local other="$1/home-unbuilt" bin="$1/unbuilt-bin" real_uname="" facts="" rc=0
  real_uname=$(command -v uname)
  mkdir -p "$other/.claude" "$bin"
  printf '#!/bin/sh\ncase "$1" in -m) echo riscv64 ;; *) exec %s "$@" ;; esac\n' "$real_uname" > "$bin/uname"
  chmod +x "$bin/uname"
  (cd "$work" && env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
    HOME="$other" AI_COUNCIL_URL="$ui" PATH="$bin:$PATH" bash "$installer" >"$work/install-unbuilt.log" 2>&1) \
    || rc=$?
  facts=$(RC="$rc" python3 - "$work" "$home" "$other" <<'PY' 2>/dev/null || echo "{}"
import json, os, subprocess, sys
work, home, other = sys.argv[1:4]
payload = json.dumps({"session_id": "smoke-install-status", "hook_event_name": "SessionStart", "source": "startup"})
def read(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
problems = []
log = open(f"{work}/install-unbuilt.log", encoding="utf-8", errors="replace").read()
left = sorted(os.listdir(f"{other}/.claude/hooks")) if os.path.isdir(f"{other}/.claude/hooks") else []
if os.environ["RC"] == "0":
    problems.append("the install with uname -m riscv64 succeeded; it must be refused (HK-D8)")
if "there is no build for this platform" not in log or "Nothing was installed" not in log:
    problems.append("the refusal does not name the platform and that nothing was installed")
if left or os.path.exists(f"{other}/.claude/settings.json"):
    problems.append(f"the refused install left {left or 'settings.json'}")
found = [h for g in read(f"{home}/.claude/settings.json").get("hooks", {}).get("SessionStart", [])
         for h in g.get("hooks", [])
         if " ".join([h.get("command", ""), *h.get("args", [])]).split()[-1:] == ["install-status"]]
if len(found) != 1:
    problems.append(f"{home}: settings.json registers {len(found)} install-status hooks on SessionStart")
else:
    env = {k: v for k, v in os.environ.items() if k != "AI_COUNCIL_HOOKS_ROOT"}
    env.update(HOME=home, AI_COUNCIL_HOOK_LOG="0", AI_COUNCIL_STATE_ROOT=f"{work}/state")
    hook = found[0]
    argv = [hook["command"], *hook["args"]] if hook.get("args") else ["sh", "-c", hook["command"]]
    run = subprocess.run(argv, input=payload, capture_output=True,
                         encoding="utf-8", errors="replace", timeout=20, env=env, check=False)
    out = run.stdout.strip()
    try:
        answer = json.loads(out) if out else {}
    except ValueError:
        answer = None
    said = answer.get("systemMessage", "") if isinstance(answer, dict) and set(answer) <= {"systemMessage"} else None
    # It may say other things this computer's install left — a level an agent's target refused
    # (refused-level-reported's subject) — never that the program cannot run.
    if run.returncode != 0 or said is None or "hook program" in said:
        problems.append(f"{home}: the registered hook said {out!r} (exit {run.returncode})")
print(json.dumps({"verdict": "; ".join(problems) or "said"}))
PY
)
  assert_json "hooks-install[program-trouble-is-said] a machine the hook program cannot run on is refused in words with nothing written, and the SessionStart hook the install registered answers" \
    "d.get('verdict')" "said" "$facts"
}

# hooks-install[machine-reported] (HK-7.4, HK-D11): an install with a key tells Council what it left —
# the person's own list (Profile → My computers) and System Health → Machines show the computer and
# what its record says. The computer is installed here with a key the leg mints; its record must
# agree with itself — "fully working" exactly when it names no problem. The key is revoked after the
# leg, and the computers are removed. Red on an installer that does not run `council-hooks report-machine` and on a
# program without it (tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py).
#
# hooks-install[refused-level-reported] (HK-7.5, defect 7c651673): a second computer, under the same
# key, whose Codex keeps a hooks.json that is not an object, so Codex's target refuses the hooks
# level. Council's record of that computer names Codex without hooks, says why, and the computer
# does not fully work. Red on an installer that names levels from the registry instead of from what
# each target wrote.
#
# hooks-install[unchecked-level-reported] (HK-6.5, HK-D14): the same computer keeps ~/.cursor, so
# Cursor is found and gets Council's hooks, built from Cursor's documentation and never run in a live
# Cursor. Council's record names them installed and not checked live, and not among what Cursor lacks
# — the Machines tab reads them from there. Red on an installer that files the level under `missing`.
_hooks_machine_reported() {
  local work="$1" ui="$2" installer="$3"
  local home="$1/home-reported" minted="" key="" key_id="" facts=""
  local refused_home="$1/home-refused"
  minted=$(smoke_curl -s -X POST "$ui/api/v1/profile/api-keys?name=smoke-hooks-machine" 2>/dev/null || echo "")
  IFS=$'\t' read -r key key_id < <(printf '%s' "$minted" | python3 -c '
import json, sys
try:
    answer = json.load(sys.stdin)
except ValueError:
    answer = {}
print(answer.get("raw_key", ""), answer.get("id", ""), sep="\t")' 2>/dev/null || printf '\t\n')
  if [ -z "$key" ]; then
    warn "no API key could be minted for the computer check" \
      "that an install tells Council about its computer is NOT verified on this run"
    return 0
  fi
  mkdir -p "$home/.claude"
  (cd "$work" && env -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
    HOME="$home" AI_COUNCIL_URL="$ui" AI_COUNCIL_API_TOKEN="$key" \
    bash "$installer" >"$work/install-reported.log" 2>&1) || true
  mkdir -p "$refused_home/.claude" "$refused_home/.codex" "$refused_home/.cursor"
  printf '["not", "an", "object"]\n' > "$refused_home/.codex/hooks.json"
  (cd "$work" && env -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR -u CODEX_HOME \
    HOME="$refused_home" AI_COUNCIL_URL="$ui" AI_COUNCIL_API_TOKEN="$key" \
    bash "$installer" >"$work/install-refused.log" 2>&1) || true
  facts=$(KEY="$key" UI="$ui" SESSION="${AUTH#Authorization: }" \
    python3 - "$home/.claude/hooks/.ai-council-machine-id" "$refused_home/.claude/hooks/.ai-council-machine-id" \
    <<'PY' 2>/dev/null || echo "{}"
import json, os, sys, urllib.request
def read_id(path):
    try:
        return open(path, encoding="utf-8").read().strip()
    except OSError:
        return ""
ident, refused_ident = read_id(sys.argv[1]), read_id(sys.argv[2])
def listed(path, credential):
    try:
        request = urllib.request.Request(os.environ["UI"] + path, headers={"Authorization": credential})
        with urllib.request.urlopen(request, timeout=20) as answer:  # noqa: S310 — the smoke's own origin
            return json.load(answer).get("machines", [])
    except (OSError, ValueError) as exc:
        return f"{path} answered {exc}"
mine = listed("/api/v1/profile/machines", "Bearer " + os.environ["KEY"])
every = listed("/api/v1/admin/system-health/machines", os.environ["SESSION"])
if not ident:
    verdict = "the install left no .ai-council-machine-id: council-hooks report-machine did not run"
elif isinstance(mine, str) or isinstance(every, str):
    verdict = mine if isinstance(mine, str) else every
else:
    own = [m for m in mine if m.get("machine_id") == ident]
    seen = [m for m in every if m.get("machine_id") == ident]
    if not own:
        verdict = f"the person's own list does not hold computer {ident} (it holds {len(mine)})"
    elif bool(own[0].get("fully_working")) == bool(own[0].get("problems")):
        verdict = (f"the record disagrees with itself: fully_working={own[0].get('fully_working')!r}, "
                   f"problems={own[0].get('problems')!r}")
    elif not seen:
        verdict = f"System Health does not list computer {ident}"
    else:
        verdict = "reported"
def refused_verdict():
    if not refused_ident:
        return "the second install left no .ai-council-machine-id: council-hooks report-machine did not run"
    if isinstance(mine, str):
        return mine
    own = [m for m in mine if m.get("machine_id") == refused_ident]
    if not own:
        return f"the person's own list does not hold computer {refused_ident}"
    codex = [a for a in own[0].get("agents", []) if a.get("id") == "codex"]
    if not codex:
        return f"the record of computer {refused_ident} names no Codex: {own[0].get('agents')}"
    if "hooks" in codex[0].get("installed", []):
        return f"Codex is recorded with hooks installed, which its target refused: {codex[0]}"
    if not [m for m in codex[0].get("missing", []) if m.startswith("hooks: ")]:
        return f"Codex's missing levels do not name hooks and why: {codex[0].get('missing')}"
    if own[0].get("fully_working") or not [p for p in own[0].get("problems", []) if "Codex" in p]:
        return f"the computer does not say Codex runs without hooks: {own[0].get('problems')}"
    return "reported"
def unchecked_verdict():
    if not refused_ident or isinstance(mine, str):
        return "the second computer is not in the person's own list"
    own = [m for m in mine if m.get("machine_id") == refused_ident]
    cursor = [a for a in (own[0].get("agents", []) if own else []) if a.get("id") == "cursor"]
    if not cursor:
        return f"the record of computer {refused_ident} names no Cursor, though ~/.cursor is there"
    said = cursor[0]
    if "hooks" not in said.get("installed", []):
        return f"Cursor is recorded without hooks: {said}"
    if not [x for x in said.get("not_checked_live", []) if x.startswith("hooks: ")]:
        return f"Council is not told Cursor's hooks are not checked live: {said}"
    if [x for x in said.get("missing", []) if x.startswith("hooks")]:
        return f"Cursor's installed hooks are recorded among what it lacks: {said.get('missing')}"
    return "reported"
print(json.dumps({"verdict": verdict, "machine": ident, "refused": refused_verdict(),
                  "unchecked": unchecked_verdict(), "refused_machine": refused_ident}))
PY
)
  assert_json "hooks-install[machine-reported] an install with a key tells Council what it left: the person's own list and System Health show the computer, and its record agrees with itself" \
    "d.get('verdict')" "reported" "$facts"
  assert_json "hooks-install[refused-level-reported] a level an agent's target refused is not recorded installed: Council names Codex without hooks, says why, and the computer does not fully work" \
    "d.get('refused')" "reported" "$facts"
  assert_json "hooks-install[unchecked-level-reported] a level installed and never checked in a live agent is recorded as that: Council names Cursor's hooks installed and not checked live, never among what it lacks" \
    "d.get('unchecked')" "reported" "$facts"
  local machine="" field=""
  for field in machine refused_machine; do
    machine=$(printf '%s' "$facts" | python3 -c "import json,sys; print(json.load(sys.stdin).get('$field',''))" 2>/dev/null || echo "")
    [ -n "$machine" ] && curl -s -o /dev/null --max-time 10 -X DELETE -H "Authorization: Bearer $key" \
      "$ui/api/v1/profile/machines/$machine" || true
  done
  [ -n "$key_id" ] && smoke_note_reclaim "API key $key_id" "$(smoke_curl -s -o /dev/null -w '%{http_code}' \
    -X DELETE "$ui/api/v1/profile/api-keys/$key_id" || echo 000)"
  return 0
}

# hooks-install[bridge-keeps-the-install-current] (HK-D21): a computer with Claude Desktop alone — an
# agent Council puts no hooks into — is installed from the stand with a key, and the MCP server the
# install registered in Desktop's config is started the way Desktop starts it: the command, its args
# and its env, nothing of the person's environment but HOME and PATH, the client gone at once. Its
# detached check must leave `verdict=up-to-date` (the install was just taken from this stand, so the
# answer is known before the run). The check then reports the computer: the leg waits until Council's
# record carries that verdict, forgets the computer and revokes the key, so no late report outlives the
# leg on the stand. Red on an installer that registers
# the bridge without --self-update and on a bridge that ignores it
# (tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py).
_hooks_bridge_keeps_the_install_current() {
  local work="$1" ui="$2" installer="$3"
  local home="$1/home-bridge" minted="" key="" key_id="" facts="" machine=""
  minted=$(smoke_curl -s -X POST "$ui/api/v1/profile/api-keys?name=smoke-hooks-bridge" 2>/dev/null || echo "")
  IFS=$'\t' read -r key key_id < <(printf '%s' "$minted" | python3 -c '
import json, sys
try:
    answer = json.load(sys.stdin)
except ValueError:
    answer = {}
print(answer.get("raw_key", ""), answer.get("id", ""), sep="\t")' 2>/dev/null || printf '\t\n')
  if [ -z "$key" ]; then
    warn "no API key could be minted for the bridge check" \
      "that Claude Desktop's bridge keeps the install current is NOT verified on this run"
    return 0
  fi
  mkdir -p "$home/.config/Claude"
  (cd "$work" && env -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
    HOME="$home" AI_COUNCIL_URL="$ui" AI_COUNCIL_API_TOKEN="$key" \
    bash "$installer" >"$work/install-bridge.log" 2>&1) || true
  rm -f "$home/.claude/hooks/.self-update-attempt" "$home/.claude/hooks/.self-update-status"
  facts=$(KEY="$key" UI="$ui" python3 - "$home" "$work" <<'PY' 2>/dev/null || echo "{}"
import json, os, subprocess, sys, time, urllib.request
home, work = sys.argv[1:3]
status_file = f"{home}/.claude/hooks/.self-update-status"
try:
    entry = json.load(open(f"{home}/.config/Claude/claude_desktop_config.json"))["mcpServers"]["ai-council"]
except (OSError, ValueError, KeyError) as exc:
    print(json.dumps({"verdict": f"Desktop's config holds no ai-council server: {exc!r}"}))
    sys.exit(0)
env = {"HOME": home, "PATH": "/usr/bin:/bin", **entry.get("env", {})}
try:
    subprocess.run([entry["command"], *entry.get("args", [])], env=env, cwd=work, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
except (OSError, subprocess.SubprocessError) as exc:
    print(json.dumps({"verdict": f"the registered bridge did not run: {exc!r}"}))
    sys.exit(0)
status, deadline = "", time.monotonic() + 20
while time.monotonic() < deadline and "verdict=" not in status:
    time.sleep(0.2)
    status = open(status_file).read() if os.path.isfile(status_file) else ""
kept = "verdict=up-to-date" in status
machine, deadline = "", time.monotonic() + 15
while kept and not machine and time.monotonic() < deadline:
    request = urllib.request.Request(f"{os.environ['UI']}/api/v1/profile/machines",
                                     headers={"Authorization": f"Bearer {os.environ['KEY']}"})
    try:
        rows = json.load(urllib.request.urlopen(request, timeout=10)).get("machines", [])  # noqa: S310
    except (OSError, ValueError):
        rows = []
    machine = next((r["machine_id"] for r in rows if "up-to-date" in str(r.get("self_update", ""))), "")
    if not machine:
        time.sleep(0.2)
print(json.dumps({"machine": machine, "verdict": "kept" if kept else
                  f"no up-to-date verdict after the bridge {entry.get('args')!r} started: {status.strip()!r}"}))
PY
)
  assert_json "hooks-install[bridge-keeps-the-install-current] a computer with Claude Desktop alone is checked against Council when Desktop starts Council's bridge" \
    "d.get('verdict')" "kept" "$facts"
  machine=$(cat "$home/.claude/hooks/.ai-council-machine-id" 2>/dev/null || echo "")
  [ -n "$machine" ] && curl -s -o /dev/null --max-time 10 -X DELETE -H "Authorization: Bearer $key" \
    "$ui/api/v1/profile/machines/$machine" || true
  [ -n "$key_id" ] && smoke_note_reclaim "API key $key_id" "$(smoke_curl -s -o /dev/null -w '%{http_code}' \
    -X DELETE "$ui/api/v1/profile/api-keys/$key_id" || echo 000)"
  return 0
}

# hooks-install[update-reaches-every-agent], [update-installs-a-new-agent], [update-clears-a-gone-agent],
# [update-clears-a-retired-agent] (HK-7.6, HK-7.36): a computer with Claude Code and Cline is installed
# from the stand; then Claude Code loses Council's skill (as an older install would have left it), Kiro
# appears, Cline leaves, and what the program before HK-D19 left for Roo Code and Aider is put back
# with their rows of the install's report (council-hooks/tests/fixtures/retired/, recorded from that
# program). The recorded version is made stale and the installed hook program's self-update is
# started as a SessionStart: the installer its detached check runs must put the skill back, install
# into Kiro and name it, take Council's rules out of ~/Documents/Cline/Rules — outside the folder
# that left — and its hook files with the ~/Documents/Cline/Hooks it made for them, and name that,
# and take Council out of Roo Code and Aider, which it no longer supports,
# keeping the person's files there and saying why. The agents are ones found by their folder alone,
# so the gate host's PATH cannot find them; one that is on PATH is declared NOT verified. Red on an
# installer that installs only into Claude Code, that writes no notice, and that leaves a gone or a
# retired agent's entries (tests/unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken.py).
_hooks_update_follows_the_agents() {
  local work="$1" ui="$2" installer="$3"
  local home="$1/home-follows" status="" waited=0 facts="" person_rules="" agent=""
  local hooks="$1/home-follows/.claude/hooks" retired="$SCRIPT_DIR/../../council-hooks/tests/fixtures/retired"
  for agent in cline kiro-cli kiro; do
    if command -v "$agent" >/dev/null 2>&1; then
      warn "$agent is on this host's PATH, so its agent is found in every sandbox" \
        "that an update follows the agents on a computer is NOT verified on this run"
      return 0
    fi
  done
  person_rules=$'# my rules\nAnswer briefly.\n'
  mkdir -p "$home/.claude" "$home/.cline/data/db" "$home/Documents/Cline/Rules" "$home/.roo/rules"
  printf '%s' "$person_rules" > "$home/Documents/Cline/Rules/mine.md"
  printf '%s' "$person_rules" > "$home/.roo/rules/mine.md"
  (cd "$work" && env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
    HOME="$home" AI_COUNCIL_URL="$ui" bash "$installer" >"$work/install-follows.log" 2>&1) || true
  rm -f "$home/.claude/skills/ai-council"
  mkdir -p "$home/.kiro"
  rm -rf "$home/.cline"
  python3 - "$hooks" "$home" "$retired" <<'PY' 2>/dev/null || true
import json, os, shutil, sys
hooks, home, retired = sys.argv[1:4]
path = f"{hooks}/.ai-council-hooks-state.json"
state = json.load(open(path, encoding="utf-8"))
state["version"] = "5" * 64  # stale, and not the all-zero digest a lying Council serves
json.dump(state, open(path, "w", encoding="utf-8"))
for file in (".roo/rules/ai-council.md", ".aider/ai-council.md"):
    os.makedirs(os.path.dirname(f"{home}/{file}"), exist_ok=True)
    shutil.copyfile(f"{retired}/home/{file}", f"{home}/{file}")
conf = open(f"{retired}/aider.conf.yml", encoding="utf-8").read().replace("@HOME@", home)
open(f"{home}/.aider.conf.yml", "w", encoding="utf-8").write(conf)
os.makedirs(f"{home}/.roo/skills", exist_ok=True)
os.symlink(f"{hooks}/ai-council-conventions/skills/ai-council", f"{home}/.roo/skills/ai-council")
report = json.load(open(f"{hooks}/.ai-council-install-report.json", encoding="utf-8"))
report["agents"] += json.load(open(f"{retired}/report-agents.json", encoding="utf-8"))
json.dump(report, open(f"{hooks}/.ai-council-install-report.json", "w", encoding="utf-8"))
PY
  rm -f "$hooks/.self-update-attempt" "$hooks/.self-update-status"
  printf '{"session_id":"smoke-hooks-follows","hook_event_name":"SessionStart","source":"startup"}' \
    | (cd "$work" && env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_URL -u AI_COUNCIL_URL -u CLAUDE_CONFIG_DIR \
      HOME="$home" AI_COUNCIL_HOOK_LOG=0 "$hooks/ai-council-bin/council-hooks" --agent claude-code self-update \
      >/dev/null 2>&1) || true
  # The hook hands the check to a detached copy and returns; the copy writes `updating` within
  # seconds, runs the installer and replaces it with its own verdict. No status after 20 s is a hook
  # that did not run (no program on this archive) — not one to wait out; `updating`, up to 180 s.
  status=$(cat "$hooks/.self-update-status" 2>/dev/null || echo "")
  while [ "$waited" -lt 180 ]; do
    case "$status" in
      "") [ "$waited" -lt 20 ] || break; sleep 1; waited=$((waited + 1)) ;;
      *verdict=updating*) sleep 1; waited=$((waited + 1)) ;;
      *) break ;;
    esac
    status=$(cat "$hooks/.self-update-status" 2>/dev/null || echo "")
  done
  facts=$(STATUS="$status" PERSON="$person_rules" python3 - "$home" <<'PY' 2>/dev/null || echo "{}"
import json, os, sys
home = sys.argv[1]
def read(path):
    try:
        return open(path, encoding="utf-8").read()
    except OSError:
        return ""
status = os.environ["STATUS"]
person = os.environ["PERSON"]
notice = read(f"{home}/.claude/hooks/.ai-council-update-notice")
updated = "verdict=updated" in status
def verdict(ok, why):
    return "held" if updated and ok else (why if updated else f"the update did not finish: {status!r}")
skill = f"{home}/.claude/skills/ai-council"
cline = f"{home}/Documents/Cline/Rules"
# The install made this directory for Cline's hook files alone; the takeout leaves no empty one (5a6f4911).
cline_hooks = f"{home}/Documents/Cline/Hooks"
left = [f for f in (".roo/rules/ai-council.md", ".roo/skills/ai-council", ".aider/ai-council.md")
        if os.path.lexists(f"{home}/{f}")]
aider = read(f"{home}/.aider.conf.yml")
print(json.dumps({
    "every": verdict(os.path.islink(skill) and os.path.isfile(f"{skill}/SKILL.md"),
                     "Claude Code's skill was not put back: the update did not run its target"),
    "new": verdict("AI Council is connected to" in read(f"{home}/.kiro/steering/ai-council.md")
                   and "AI Council is now also in Kiro" in notice,
                   f"Kiro has no rules from Council or the notice does not name it: {notice!r}"),
    "gone": verdict(not os.path.lexists(f"{cline}/ai-council.md") and read(f"{cline}/mine.md") == person
                    and not os.path.lexists(cline_hooks)
                    and "Cline is no longer on this machine" in notice,
                    f"{cline} holds {sorted(os.listdir(cline)) if os.path.isdir(cline) else []}, "
                    f"{cline_hooks} is {'there' if os.path.lexists(cline_hooks) else 'gone'}, the notice {notice!r}"),
    "retired": verdict(not left and aider == "# my aider\nread:\n  - CONVENTIONS.md\nauto-commits: false\n"
                       and read(f"{home}/.roo/rules/mine.md") == person
                       and "AI Council no longer supports Roo Code" in notice
                       and "AI Council no longer supports Aider" in notice,
                       f"left {left}, ~/.aider.conf.yml is {aider!r}, the notice {notice!r}"),
}))
PY
)
  assert_json "hooks-install[update-reaches-every-agent] a self-update runs the target of every agent Council is in" \
    "d.get('every')" "held" "$facts"
  assert_json "hooks-install[update-installs-a-new-agent] an agent found since the install gets Council on the next update, and the notice names it" \
    "d.get('new')" "held" "$facts"
  assert_json "hooks-install[update-clears-a-gone-agent] an agent that left takes Council's entries outside its folder with it, the update finishes and the notice names it" \
    "d.get('gone')" "held" "$facts"
  assert_json "hooks-install[update-clears-a-retired-agent] an update takes Council out of the agents it no longer supports, keeps the person's files there and the notice says why" \
    "d.get('retired')" "held" "$facts"
  return 0
}

hooks_install_leg() {
  # Initialised, not merely declared — `local x` leaves x UNSET under `set -u`,
  # and this file runs with it on.
  local ui="${SMOKE_UI_URL:-http://localhost}" project="${1:-}"
  local work="" home="" hooks="" pkg="" installer="" archive=""
  local inst_code="" tar_code="" sha_adv="" sha_real="" served_sha="" archived_sha=""
  local tree_sha="" stale=""
  local state="" config="" edited_hook="" marker="" notice="" first="" again="" facts=""
  local program_facts=""

  # A SKIP line, not a `warn`: the switch is a decision the fixture makes, and the
  # offline gate counts warnings ("1 warned" is an assertion there). Every other
  # switched-off leg reports itself the same way. A skip forced by the STAND
  # (no archive, skewed installer) is a `warn` below, because that one is news.
  if [ "${SMOKE_HOOKS_INSTALL_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  hooks install leg (SMOKE_HOOKS_INSTALL_LEG=0) — the install one-liner is NOT verified on this run"
    return 0
  fi

  echo ""
  echo "--- 16p. Hooks: the install one-liner survives an update and says what it replaced ---"

  work=$(mktemp -d "${TMPDIR:-/tmp}/ai-council-smoke-hooks.XXXXXX") || work=""
  if [ -z "$work" ]; then
    warn "could not stage a working directory" \
      "the install one-liner is NOT verified on this run"
    return 0
  fi
  home="$work/home"
  hooks="$home/.claude/hooks"
  pkg="$hooks/ai-council-conventions"
  installer="$work/install-hooks.sh"
  archive="$work/ai-council-hooks.tar.gz"
  # A machine with Claude Code: the installer installs only into agents it finds (HK-7.2), and the
  # leg must not depend on whether the gate host has `claude` on PATH.
  mkdir -p "$home/.claude"

  # --- the channel: what a remote machine fetches, from the origin it fetches it from ---
  inst_code=$(curl -s -o "$installer" -w "%{http_code}" --max-time 20 \
    "$ui/install-hooks.sh" || echo "000")
  tar_code=$(curl -s -o "$archive" -w "%{http_code}" --max-time 60 \
    "$ui/agent/ai-council-hooks.tar.gz" || echo "000")
  sha_adv=$(curl -s --max-time 10 "$ui/agent/ai-council-hooks.tar.gz.sha256" \
    | tr -d '[:space:]' || echo "")
  assert_json "hooks-install[channel-served] the Council serves the installer and the hooks archive" \
    "d['installer']+'/'+d['archive']" "200/200" \
    "{\"installer\":\"$inst_code\",\"archive\":\"$tar_code\"}"
  # The Windows loader (`irm <origin>/install-hooks.ps1 | iex`): served, and this tree's. Only served
  # here — nothing on this host runs PowerShell; a Windows install is checked on a VM (HK-4.1).
  ps1_code=$(curl -s -o "$work/install-hooks.ps1" -w "%{http_code}" --max-time 20 \
    "$ui/install-hooks.ps1" || echo "000")
  ps1_served=$(_hooks_sha256 "$work/install-hooks.ps1" 2>/dev/null || echo "none")
  ps1_tree=$(_hooks_sha256 "$SCRIPT_DIR/../install-hooks.ps1" 2>/dev/null || echo "unreadable")
  assert_json "hooks-install[windows-loader-served] the Council serves this tree's Windows loader" \
    "d['code']=='200' and d['served']==d['tree']" "True" \
    "{\"code\":\"$ps1_code\",\"served\":\"$ps1_served\",\"tree\":\"$ps1_tree\"}"
  if [ "$inst_code" != "200" ] || [ "$tar_code" != "200" ]; then
    # DECLARED: every assertion below installs FROM these two files.
    warn "the installer or the archive did not arrive (HTTP $inst_code / $tar_code)" \
      "installing, updating and the notice are NOT verified on this run"
    rm -rf "$work"
    return 0
  fi

  # The digest the self-update compares against its recorded version. Computed
  # here rather than trusted: a route that serves yesterday's digest beside
  # today's archive is exactly the drift the tarball-covers-registrations gate
  # exists for, one channel over.
  sha_real=$(python3 -c "import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())" \
    "$archive" 2>/dev/null || echo "unreadable")
  assert_json "hooks-install[digest-advertised] the advertised sha256 is this archive's" \
    "d['advertised']==d['actual'] and len(d['actual'])==64" "True" \
    "{\"advertised\":\"$sha_adv\",\"actual\":\"$sha_real\"}"

  # Skew guard — see the header. Compared by content, not mtime. The archive's copy
  # is extracted to a file first: hashed straight off a `tar | python3` pipe, an
  # archive WITHOUT the installer came out as the digest of empty input and read
  # as "a different installer".
  served_sha=$(_hooks_sha256 "$installer")
  if tar xzf "$archive" -O install-hooks.sh >"$work/archived-install-hooks.sh" 2>/dev/null; then
    archived_sha=$(_hooks_sha256 "$work/archived-install-hooks.sh")
  fi
  if [ -z "$archived_sha" ] || [ "$served_sha" != "$archived_sha" ]; then
    # WHICH copy is stale decides the remedy, so it is measured against the tree
    # this smoke runs from rather than assumed. The first version assumed the
    # archive was baked into the ui image and said to rebuild it; on a dev stand
    # the override bind-mounts infrastructure/agent-artifacts over that path, so
    # the rebuild reached nothing served (2026-09-23: ui rebuilt, the skew stood).
    tree_sha=$(_hooks_sha256 "$SCRIPT_DIR/../install-hooks.sh")
    if [ -z "$archived_sha" ]; then
      stale="the archive carries no install-hooks.sh at all"
    elif [ -z "$tree_sha" ]; then
      stale="this tree's scripts/install-hooks.sh could not be read, so which copy is stale is unknown"
    elif [ "$served_sha" = "$tree_sha" ]; then
      stale="the archive is older than this tree: a dev stand serves /agent/ from infrastructure/agent-artifacts, which hides the archive inside the ui image, so rebuilding that image changes nothing served — republish it: docker compose -f infrastructure/docker-compose.yml -f infrastructure/docker-compose.override.yml up --build --no-deps agent-files"
    elif [ "$archived_sha" = "$tree_sha" ]; then
      stale="the served installer is older than this tree: the ui container does not serve this tree's install-hooks.sh — recreate ui from both compose files"
    else
      stale="neither copy is this tree's install-hooks.sh: the stand was not built from this tree"
    fi
    warn "the served install-hooks.sh and the one inside the archive are different files (served ${served_sha:0:12}, archived ${archived_sha:0:12}, tree ${tree_sha:0:12})" \
      "$stale; installing, updating and the notice are NOT verified on this run"
    rm -rf "$work"
    return 0
  fi

  # --- first install: download mode, because no hooks dir sits beside the script ---
  # CLAUDE_CONFIG_DIR is unset along with the operator's credentials: it OUTRANKS
  # HOME for Claude Code, and the installer registers through `claude mcp
  # remove/add --scope user` and edits that same config — so an exported one
  # would have had the gate replace the operator's real registration.
  # `sh`, as the command Profile → API Keys hands out runs it: the loader is POSIX sh (HK-D8, HK-D16).
  if ! (cd "$work" && env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
        HOME="$home" AI_COUNCIL_URL="$ui" sh "$installer" >"$work/install-1.log" 2>&1); then
    if grep -q "the AI Council hook program cannot run on this machine" "$work/install-1.log"; then
      # A machine the archive has no working program for is refused (HK-D8): on the stand that is the
      # archive's defect, not an unverified run.
      facts=$(python3 -c 'import json, sys; print(json.dumps({"verdict": "refused: " + " ".join(open(sys.argv[1], encoding="utf-8", errors="replace").read().split())[-600:]}))' \
        "$work/install-1.log" 2>/dev/null || echo "{}")
      assert_json "hooks-install[program-runs] the first install put this machine's hook program in place and it answers" \
        "d.get('verdict')" "installed" "$facts"
    else
      warn "the first install exited non-zero: $(tail -n 3 "$work/install-1.log" 2>/dev/null | tr '\n' ' ')" \
        "installing, updating and the notice are NOT verified on this run"
    fi
    rm -rf "$work"
    return 0
  fi
  state="$hooks/.ai-council-hooks-state.json"
  config="$pkg/config.json"
  facts=$(python3 - "$state" "$hooks/.ai-council-hooks-config.packaged.json" <<'PY' 2>/dev/null || echo "{}"
import json, os, sys
try:
    state = json.load(open(sys.argv[1], encoding="utf-8"))
except Exception:
    state = {}
print(json.dumps({
    "mode": state.get("mode", ""),
    "files": len(state.get("files") or {}),
    "packaged": os.path.isfile(sys.argv[2]),
}))
PY
)
  assert_json "hooks-install[manifest-recorded] a first install records the file manifest and the packaged defaults" \
    "d.get('mode')=='download' and d.get('files',0)>0 and d.get('packaged') is True" "True" "$facts"

  # The verdict carries its own cause: assert_json prints only what the expression gave.
  program_facts=$(python3 - "$hooks/ai-council-bin/council-hooks" "$state" <<'PY' 2>/dev/null || echo "{}"
import json, subprocess, sys
program, state_path = sys.argv[1:]
try:
    recorded = str(json.load(open(state_path, encoding="utf-8")).get("program") or "")
except Exception:
    recorded = ""
try:
    answer = subprocess.run([program, "version"], capture_output=True, text=True, timeout=10, check=False)
    said = (answer.stdout + answer.stderr).strip()
    answered = answer.returncode == 0 and said.startswith("council-hooks ")
except Exception as exc:
    answered, said = False, str(exc)
fine = answered and recorded and not recorded.startswith("unavailable")
print(json.dumps({"verdict": "runs" if fine else f"the install recorded {recorded!r}; 'version' gave {said!r}"}))
PY
)
  assert_json "hooks-install[program-runs] the first install put this machine's hook program in place and it answers" \
    "d.get('verdict')" "runs" "$program_facts"

  # Only the Claude Code line is asserted: what else is found depends on the operator's PATH.
  facts=$(python3 - "$work/install-1.log" <<'PY' 2>/dev/null || echo "{}"
import json, sys
lines = open(sys.argv[1], encoding="utf-8", errors="replace").read().splitlines()
start = next((i for i, line in enumerate(lines) if line.startswith("Agents on this machine (found by the hook program")), None)
listed = []
for line in lines[start + 1:] if start is not None else []:
    if not line.strip():
        break
    listed.append(line)
claude = [line for line in listed if line.startswith("  - Claude Code (")]
named = len(claude) == 1 and claude[0].endswith("): Council installed hooks, mcp, skill")
said = [line for line in lines if line.startswith(("Agents on this machine", "[warn] the agents on this machine"))]
print(json.dumps({"verdict": "named" if named else f"the install said {said[:1]!r}, listing {listed[:3]!r}"}))
PY
)
  assert_json "hooks-install[agents-named] the first install named the agents it found and what it put into each, from the program's registry" \
    "d.get('verdict')" "named" "$facts"

  # --- the user edits a config key that was never on the old whitelist, and a hook ---
  marker="// smoke local edit $$-$(date +%s)"
  edited_hook="$pkg/opencode_plugin/ai-council.js"
  python3 - "$config" <<'PY' 2>/dev/null || true
import json, sys
p = sys.argv[1]
cfg = json.load(open(p, encoding="utf-8"))
cfg["batch_debounce_minutes"] = 30
json.dump(cfg, open(p, "w", encoding="utf-8"), indent=2)
PY
  printf '%s\n' "$marker" >> "$edited_hook" 2>/dev/null || true

  # --- second install: the update road (isolated exactly as the first) ---
  if ! (cd "$work" && env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_URL -u CLAUDE_CONFIG_DIR \
        HOME="$home" AI_COUNCIL_URL="$ui" bash "$installer" >"$work/install-2.log" 2>&1); then
    warn "the second install exited non-zero: $(tail -n 3 "$work/install-2.log" 2>/dev/null | tr '\n' ' ')" \
      "the update road and the notice are NOT verified on this run"
    rm -rf "$work"
    return 0
  fi
  assert_json "hooks-install[user-config-survives] a config key the user changed is still theirs after the update" \
    "d.get('batch_debounce_minutes')" "30" "$(cat "$config" 2>/dev/null || echo '{}')"

  notice="$hooks/.ai-council-update-notice"
  facts=$(MARKER="$marker" python3 - "$hooks" "$edited_hook" "$notice" <<'PY' 2>/dev/null || echo "{}"
import glob, json, os, sys
hooks, edited, notice = sys.argv[1:4]
marker = os.environ["MARKER"]
copies = glob.glob(os.path.join(hooks, ".ai-council-hooks-edited-*", "ai-council-conventions", "opencode_plugin", "ai-council.js"))
def has(path):
    try:
        return marker in open(path, encoding="utf-8").read()
    except OSError:
        return False
print(json.dumps({
    "replaced": not has(edited),
    "copy_kept": any(has(c) for c in copies),
    "named": os.path.isfile(notice) and "opencode_plugin/ai-council.js" in open(notice, encoding="utf-8").read(),
}))
PY
)
  assert_json "hooks-install[user-edit-kept-and-named] an edited hook is replaced, a copy is kept, and the notice names it" \
    "d.get('replaced') is True and d.get('copy_kept') is True and d.get('named') is True" "True" "$facts"

  # --- the notice reaches the next prompt, once, through the hook the install registered ---
  # The registration as Claude Code runs it: one argument a line — the program, then its args (HK-D7);
  # "shell-line" when it is a command line Claude Code would hand to `sh -c`.
  notice_hook=$(python3 - "$home/.claude/settings.json" <<'PY' 2>/dev/null || echo ""
import json, sys
settings = json.load(open(sys.argv[1], encoding="utf-8"))
wanted = ["--agent", "claude-code", "update-notice"]
hooks = [h for g in settings.get("hooks", {}).get("UserPromptSubmit", []) for h in g.get("hooks", [])]
found = [h for h in hooks if str(h.get("command", "")).endswith("/ai-council-bin/council-hooks")
         and h.get("args") == wanted]
if len(found) == 1:
    print("\n".join([found[0]["command"], *wanted]))
elif any(str(h.get("command", "")).endswith("/council-hooks " + " ".join(wanted)) for h in hooks):
    print("shell-line")
PY
)
  first="" again="" notice_argv=()
  if [ -n "$notice_hook" ] && [ "$notice_hook" != shell-line ]; then
    while IFS= read -r _word; do notice_argv+=("$_word"); done <<<"$notice_hook"
    first=$(printf '{"session_id":"smoke-hooks","hook_event_name":"UserPromptSubmit","prompt":"hi"}' \
      | HOME="$home" AI_COUNCIL_HOOK_LOG=0 "${notice_argv[@]}" 2>/dev/null || echo "")
    again=$(printf '{"session_id":"smoke-hooks","hook_event_name":"UserPromptSubmit","prompt":"hi"}' \
      | HOME="$home" AI_COUNCIL_HOOK_LOG=0 "${notice_argv[@]}" 2>/dev/null || echo "")
  fi
  facts=$(HOOK="$notice_hook" FIRST="$first" AGAIN="$again" python3 -c '
import json, os
if os.environ["HOOK"] == "shell-line":
    verdict = ("update-notice is registered as a shell line, which Claude Code runs through sh -c, "
               "not as command + args (HK-D7)")
elif not os.environ["HOOK"]:
    verdict = "settings.json registers no .../council-hooks with args --agent claude-code update-notice on UserPromptSubmit"
elif "opencode_plugin/ai-council.js" not in os.environ["FIRST"]:
    verdict = "the registered hook printed no notice naming the edited file"
elif os.environ["AGAIN"].strip():
    verdict = "the registered hook printed the notice again on the next prompt"
else:
    verdict = "once"
print(json.dumps({"verdict": verdict}))' 2>/dev/null || echo "{}")
  assert_json "hooks-install[notice-reaches-the-prompt] the registered update-notice hook prints the notice once and consumes it" \
    "d.get('verdict')" "once" "$facts"

  _hooks_program_trouble_is_said "$work" "$ui" "$installer" "$home"
  _hooks_machine_reported "$work" "$ui" "$installer"
  _hooks_bridge_keeps_the_install_current "$work" "$ui" "$installer"
  _hooks_update_follows_the_agents "$work" "$ui" "$installer"

  # --- the person takes Council out: what Council put in goes, a hook of their own stays (HK-7.2) ---
  python3 - "$home/.claude/settings.json" <<'PY' 2>/dev/null || true
import json, sys
path = sys.argv[1]
data = json.load(open(path, encoding="utf-8"))
own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/smoke-own-hook"}]}
data.setdefault("hooks", {}).setdefault("PreToolUse", []).append(own)
json.dump(data, open(path, "w", encoding="utf-8"), indent=2)
PY
  (cd "$work" && env -u AI_COUNCIL_API_TOKEN -u AI_COUNCIL_MCP_URL -u AI_COUNCIL_URL -u CLAUDE_CONFIG_DIR \
    HOME="$home" bash "$installer" --uninstall >"$work/uninstall.log" 2>&1) || true
  facts=$(python3 - "$home" <<'PY' 2>/dev/null || echo "{}"
import json, os, sys
home = sys.argv[1]
def read(path):
    try:
        return json.load(open(path, encoding="utf-8"))
    except (OSError, ValueError):
        return {}
doc = read(f"{home}/.claude/settings.json")
settings = json.dumps(doc)
servers = read(f"{home}/.claude.json").get("mcpServers") or {}
hooks = f"{home}/.claude/hooks"
# This HOME's hooks root held nothing before Council, so everything in it but the person's
# edited copies is left over -- judged by what is there, not by Council's name prefix, which
# the archive's install-hooks.sh and the self-update's files do not carry.
tree = sorted(n for n in (os.listdir(hooks) if os.path.isdir(hooks) else [])
              if not n.startswith(".ai-council-hooks-edited-"))
left = {
    "registrations": "ai-council" in settings,
    "server": "ai-council" in servers,
    "skill": os.path.lexists(f"{home}/.claude/skills/ai-council"),
    "tree": tree,
    "empty env": doc.get("env") == {},
}
kept = "/usr/local/bin/smoke-own-hook" in settings
clean = not any(left.values())
print(json.dumps({"verdict": "only-ours" if kept and clean else f"own hook kept={kept}, Council left: {left}"}))
PY
)
  assert_json "hooks-install[uninstall-takes-only-its-own] --uninstall takes Council out of Claude Code and leaves a hook of the person's own" \
    "d.get('verdict')" "only-ours" "$facts"

  _hooks_wiring "$work" "$ui" "$installer" "$project"

  rm -rf "$work"
  return 0
}
