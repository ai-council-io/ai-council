#!/usr/bin/env bash
# Gate leg 16c — one task cannot see another task's agent home.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which owns the
# PASS/FAIL counters this file increments.
#
# ## What this exists to catch
#
# Until ADR-084 the host's ``~/.claude`` was bind-mounted read-write into EVERY
# task container at once. That was deliberate — a single-FILE mount of
# ``.credentials.json`` pins the inode, and the host's atomic-rename OAuth
# refresh then never reaches the worker, which 401s forever. Mounting the
# directory fixed that and handed every task on the VM one shared writable
# namespace as the price.
#
# On 2026-08-21 an agent whose vendor session had been lost went looking for
# context on disk, found a plan another task had written 29 seconds earlier in
# ``~/.claude/plans``, read it as its own, and implemented that task's feature
# in its own clone. Two tasks, one feature, built twice and differently.
#
# ## Why this leg, when unit tests already cover the mount list
#
# They cover the LIST. What they cannot cover is whether docker honours it and
# whether a symlink into a sibling mount still resolves to a file the host
# rewrites by rename — which is the entire mechanism keeping credentials shared
# while everything else is private. That needs real containers, and this is the
# only place in the repo that has them.
#
# Mounts are built by importing the PRODUCTION builder
# (``council_agent.workspace_container``), never by assembling ``-v`` flags
# here. Two copies of that list is exactly how an isolation property passes its
# test and ships broken.
#
# ## And the MCP config each task names itself with (ADR-098)
#
# The worker's MCP config used to be rendered once per VM, so every task's calls went out as the
# same anonymous caller and a knowledge write read whichever branch ANY task of the project had
# reported last. It is rendered per task now, into the task's home, and mounted over the agent's
# config path. Three things about that need real containers: each container reads its OWN copy;
# a re-render reaches a container that is already running (the copy is rewritten in place, since a
# single-file mount pins the inode a rename would replace); and the tree the copy names is the one
# the hook inside will compute — which holds only because the stand is mounted at the spelling it
# has on the host. The work dir is reached through a symlink here so that spelling and its host
# resolution differ, and an agent hashing the wrong one answers wrongly.
#
# ## Scope, stated rather than assumed
#
# Runs on the default runtime when sysbox is absent (it is, on a dev box —
# ``docker info`` reports runc). The property under test is mount semantics and
# symlink resolution, and neither depends on the runtime; sysbox is used when
# present so prod parity is exercised where it can be. The host's real
# ``~/.claude`` is never touched: the leg builds a throwaway one.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# shellcheck source=smoke-hooks-lib.sh
source "$(dirname "${BASH_SOURCE[0]}")/smoke-hooks-lib.sh"

# Returns 0 ALWAYS — see the note on browser_transcript_leg. A leg that reports
# through its exit status takes the rest of the gate down with it.
claude_home_isolation_leg() {
  local image="" runtime_args=() tmp=""
  local host_home="" work="" work_link="" agent_mcp="" home_a=""
  # Resolved from THIS file, never from the caller's working directory: the
  # gate is run from wherever a person happens to be standing.
  local repo_root
  repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

  if ! command -v docker >/dev/null 2>&1; then
    warn "no docker — claude-home isolation leg skipped" \
      "task isolation is UNVERIFIED in this run"
    return 0
  fi
  if ! docker info >/dev/null 2>&1; then
    warn "docker is not usable — claude-home isolation leg skipped" \
      "task isolation is UNVERIFIED in this run"
    return 0
  fi

  # Prefer the real workspace image (same $HOME, same layout as production);
  # fall back to something tiny. Announced either way — a leg that silently
  # tests a different thing than it claims is worse than one that skips.
  if docker image inspect "${SMOKE_WORKSPACE_IMAGE:-ai-council-workspace:dev}" \
      >/dev/null 2>&1; then
    image="${SMOKE_WORKSPACE_IMAGE:-ai-council-workspace:dev}"
  elif docker image inspect busybox:latest >/dev/null 2>&1; then
    image="busybox:latest"
  else
    warn "no local image for the isolation leg" \
      "pull busybox or build ai-council-workspace:dev; isolation is UNVERIFIED"
    return 0
  fi
  if docker info 2>/dev/null | grep -q sysbox-runc; then
    runtime_args=(--runtime=sysbox-runc)
    echo "  ...  isolation leg: image=$image runtime=sysbox-runc"
  else
    runtime_args=()
    echo "  ...  isolation leg: image=$image runtime=default (no sysbox here;" \
         "mount semantics do not depend on it)"
  fi

  tmp="$(mktemp -d)"
  host_home="$tmp/host-claude"
  work="$tmp/work"
  work_link="$tmp/work-link"
  agent_mcp="$tmp/agent/mcp.json"
  mkdir -p "$host_home/plans" "$host_home/skills" "$work" "$tmp/agent"
  ln -s "$work" "$work_link"
  printf '%s\n' '{"mcpServers": {"ai-council": {"type": "http", "url": "http://localhost:8090/mcp", "headers": {"Authorization": "Bearer LEG-TOKEN-ONE"}}}}' >"$agent_mcp"
  printf 'shared skill\n' >"$host_home/skills/s.md"
  printf '{"seeded":true}\n' >"$host_home/settings.json"
  printf 'TOKEN-ONE\n' >"$host_home/.credentials.json"

  # EVERY command below is status-safe: this file runs under the smoke's
  # `set -euo pipefail`, so one non-zero status inside a cleanup helper ends the
  # whole SCRIPT at that line — measured, on this very file's sibling leg.
  _iso_cleanup() {
    docker rm -f smoke-claude-iso-a smoke-claude-iso-b >/dev/null 2>&1 || true
    # The containers wrote as root, so the host user cannot delete what they
    # left. Sweep it from inside one more throwaway container before removing
    # the directory, or every run leaves debris in /tmp — and debris is what
    # makes people stop running a gate.
    if [ -n "$tmp" ]; then
      docker run --rm -v "$tmp:/sweep" "$image" \
        sh -c 'rm -rf /sweep/work /sweep/host-claude' >/dev/null 2>&1 || true
      rm -rf "$tmp" || true
    fi
    return 0
  }

  # The production builder — imported, not reimplemented.
  #
  # ``uv run``, not bare python3: workspace_container imports structlog, which
  # lives in the project venv and nowhere else. And the plan is written to a
  # FILE the script names, never to stdout: structlog logs to stdout too, so a
  # single warning from the builder (a config entry it could not copy, say)
  # would land in the middle of the JSON. Measured — it produced four confusing
  # failures about credentials while the actual fault was a corrupted mount
  # plan, which is exactly the kind of misdirection a gate must not invent.
  # The work dir is passed as its SYMLINK spelling: that is the path production mounts at, and the
  # MCP-config assertions below need it to differ from its host resolution.
  if ! (cd "$repo_root" && uv run python - "$host_home" "$work_link" "$tmp/mounts.json" "$agent_mcp") \
        >"$tmp/mounts.log" 2>&1 <<'PY'
import json
import sys
from pathlib import Path

sys.path.insert(0, "services/council-agent/src")
from council_agent import workspace_container as wc  # noqa: E402
from council_agent.dispatcher import RpcDispatcher  # noqa: E402

host_home, work, out, agent_mcp = (Path(a) for a in sys.argv[1:5])
dispatcher = RpcDispatcher(work_dir=work, mcp_config_path=str(agent_mcp))
plan = {}
for task_id in ("iso-a", "iso-b"):
    home = wc.prepare_task_claude_home(
        work_dir=work, task_id=task_id, host_claude_home=host_home,
    )
    stand = work / f"task-{task_id}"
    stand.mkdir(parents=True, exist_ok=True)
    # The dispatcher's own render, as _ensure_workspace_container calls it.
    container_mcp = dispatcher._render_container_mcp(task_id, worktree=str(stand))  # noqa: SLF001
    if not container_mcp:
        raise SystemExit(f"the task's MCP config was not rendered for {task_id}")
    plan[task_id] = wc.build_mounts(
        worktree=str(stand),
        claude_home_dir=str(host_home),
        task_claude_home_dir=str(home),
        container_mcp_file=container_mcp,
        mcp_mount_path=str(agent_mcp),
        hooks_dir="",
    )
out.write_text(json.dumps(plan))
PY
  then
    warn "could not build the task mount plan" "$(tail -c 200 "$tmp/mounts.log")"
    _iso_cleanup
    return 0
  fi
  # A plan that will not parse is a leg that would go on to test nothing while
  # reporting failures about credentials. Fail loudly here instead.
  if ! python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$tmp/mounts.json" \
        2>/dev/null; then
    warn "the task mount plan is not readable JSON" \
      "isolation is UNVERIFIED: $(tail -c 200 "$tmp/mounts.log")"
    _iso_cleanup
    return 0
  fi

  _iso_docker_args() {  # task_id → the -v flags production would use
    python3 -c "
import json, sys
plan = json.load(open(sys.argv[1]))[sys.argv[2]]
for src, dst, ro in plan:
    print('-v')
    print(f'{src}:{dst}' + (':ro' if ro else ''))
" "$tmp/mounts.json" "$1"
  }

  local args_a=() args_b=()
  mapfile -t args_a < <(_iso_docker_args iso-a)
  mapfile -t args_b < <(_iso_docker_args iso-b)

  docker rm -f smoke-claude-iso-a smoke-claude-iso-b >/dev/null 2>&1 || true
  if ! docker run -d --name smoke-claude-iso-a "${runtime_args[@]}" \
        "${args_a[@]}" "$image" sleep 300 >/dev/null 2>"$tmp/run.err"; then
    warn "could not start the first isolation container" \
      "$(head -c 200 "$tmp/run.err")"
    _iso_cleanup
    return 0
  fi
  if ! docker run -d --name smoke-claude-iso-b "${runtime_args[@]}" \
        "${args_b[@]}" "$image" sleep 300 >/dev/null 2>"$tmp/run.err"; then
    warn "could not start the second isolation container" \
      "$(head -c 200 "$tmp/run.err")"
    _iso_cleanup
    return 0
  fi

  _iso_exec() {  # container, shell command → stdout (never fails the script)
    docker exec "$1" sh -c "$2" 2>/dev/null || true
  }

  # ---- 1. A task's plans are its own. The incident, as one assertion. ----
  _iso_exec smoke-claude-iso-a \
    'mkdir -p /root/.claude/plans && echo "A-PLAN" > /root/.claude/plans/mine.md'
  local seen
  seen="$(_iso_exec smoke-claude-iso-b 'cat /root/.claude/plans/mine.md 2>/dev/null || echo ABSENT')"
  if [ "$seen" = "ABSENT" ]; then
    c green "  PASS  a task cannot read another task's plans"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  task B read task A's plan out of a shared ~/.claude"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - claude home is SHARED between tasks (got: ${seen:0:60})"
  fi

  # ---- 2. …and neither is the shared HOST home polluted by it. ----
  if [ -z "$(ls -A "$host_home/plans" 2>/dev/null)" ]; then
    c green "  PASS  a task's plans do not land in the shared host home"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a task wrote into the host's ~/.claude/plans"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - task state leaked into the shared host home"
  fi

  # ---- 3. Session files are private too — the OTHER half of the namespace. ----
  _iso_exec smoke-claude-iso-a \
    'mkdir -p /root/.claude/projects && echo S > /root/.claude/projects/sess.jsonl'
  seen="$(_iso_exec smoke-claude-iso-b 'cat /root/.claude/projects/sess.jsonl 2>/dev/null || echo ABSENT')"
  if [ "$seen" = "ABSENT" ]; then
    c green "  PASS  vendor session files are private to a task"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  task B can read task A's vendor session files"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - ~/.claude/projects is shared between tasks"
  fi

  # ---- 4. Shared config still arrives. ----
  seen="$(_iso_exec smoke-claude-iso-a 'cat /root/.claude/skills/s.md 2>/dev/null || echo ABSENT')"
  if [ "$seen" = "shared skill" ]; then
    c green "  PASS  operator config still reaches a task's home"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  operator config did not reach the task home (got: ${seen:0:40})"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - shared claude config missing inside the task container"
  fi

  # ---- 5. Credentials ARE shared, in both containers. ----
  local creds_a creds_b
  creds_a="$(_iso_exec smoke-claude-iso-a 'cat /root/.claude/.credentials.json 2>/dev/null || echo ABSENT')"
  creds_b="$(_iso_exec smoke-claude-iso-b 'cat /root/.claude/.credentials.json 2>/dev/null || echo ABSENT')"
  if [ "$creds_a" = "TOKEN-ONE" ] && [ "$creds_b" = "TOKEN-ONE" ]; then
    c green "  PASS  both tasks read the one shared credential"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  credentials unreadable inside a task container"
    c red "        A=${creds_a:0:40} B=${creds_b:0:40}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - the shared credential does not resolve in the container"
  fi

  # ---- 6. The regression the shared mount existed for: atomic rename. ----
  #
  # The host refreshes the OAuth token with os.replace, which swaps the file's
  # INODE. A mount that pins the inode leaves the worker on a token that will
  # expire and cannot be fixed by any retry. This is the assertion that fails if
  # anyone "simplifies" the symlink into a copy.
  printf 'TOKEN-TWO\n' >"$host_home/.credentials.json.new"
  mv "$host_home/.credentials.json.new" "$host_home/.credentials.json"
  creds_a="$(_iso_exec smoke-claude-iso-a 'cat /root/.claude/.credentials.json 2>/dev/null || echo ABSENT')"
  creds_b="$(_iso_exec smoke-claude-iso-b 'cat /root/.claude/.credentials.json 2>/dev/null || echo ABSENT')"
  if [ "$creds_a" = "TOKEN-TWO" ] && [ "$creds_b" = "TOKEN-TWO" ]; then
    c green "  PASS  a host-side token refresh (atomic rename) reaches every task"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a refreshed token did NOT reach the containers (401-after-idle)"
    c red "        A=${creds_a:0:40} B=${creds_b:0:40}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - token refresh invisible inside the task container"
  fi

  # ---- 7. A CLI that overwrites the link is repaired on the next turn. ----
  _iso_exec smoke-claude-iso-a \
    'rm -f /root/.claude/.credentials.json && echo STALE-COPY > /root/.claude/.credentials.json'
  (cd "$repo_root" && uv run python - "$host_home" "$work") <<'PY' || true
import sys
from pathlib import Path

sys.path.insert(0, "services/council-agent/src")
from council_agent import workspace_container as wc  # noqa: E402

wc.prepare_task_claude_home(
    work_dir=Path(sys.argv[2]), task_id="iso-a",
    host_claude_home=Path(sys.argv[1]),
)
PY
  creds_a="$(_iso_exec smoke-claude-iso-a 'cat /root/.claude/.credentials.json 2>/dev/null || echo ABSENT')"
  if [ "$creds_a" = "TOKEN-TWO" ]; then
    c green "  PASS  a replaced credentials link is restored before the next turn"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a task that overwrote its credentials link stays on a stale token"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - credentials link not re-asserted (got: ${creds_a:0:40})"
  fi

  # ---- 8. The task home is not inside the worktree. ----
  #
  # If it were, every task's diff would carry the agent's own scratch state and
  # a reviewer would be reading session files as if they were the change.
  home_a="$work/task-iso-a.claude"
  ( cd "$work/task-iso-a" && git init -q . 2>/dev/null ) || true
  local dirty
  dirty="$( cd "$work/task-iso-a" && git status --porcelain 2>/dev/null | head -c 100 )"
  if [ -d "$home_a" ] && [ -z "$dirty" ]; then
    c green "  PASS  the task's agent home stays out of its git diff"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  the agent home shows up in the task's working tree"
    c red "        git status: ${dirty:0:80}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - per-task claude home pollutes the stand"
  fi

  # ---- 9. Each task container reads ITS OWN MCP config. ----
  #
  # One copy per VM is the defect: every task then calls Council as the same nameless caller.
  _iso_mcp_header() {  # config text on stdin, header name -> its value, or "" (never fails)
    python3 -c '
import json, sys
try:
    entry = json.loads(sys.stdin.read())["mcpServers"]["ai-council"]
    print(entry.get("headers", {}).get(sys.argv[1], ""))
except Exception:
    print("")
' "$1" 2>/dev/null || true
  }
  local cfg_a cfg_b session_a session_b source_a
  cfg_a="$(_iso_exec smoke-claude-iso-a "cat '$agent_mcp'")"
  cfg_b="$(_iso_exec smoke-claude-iso-b "cat '$agent_mcp'")"
  session_a="$(printf '%s' "$cfg_a" | _iso_mcp_header X-AI-Council-Session-ID)"
  session_b="$(printf '%s' "$cfg_b" | _iso_mcp_header X-AI-Council-Session-ID)"
  source_a="$(printf '%s' "$cfg_a" | _iso_mcp_header X-AI-Council-Session-Source)"
  if [ "$session_a" = "iso-a" ] && [ "$session_b" = "iso-b" ] && [ "$source_a" = "spawner" ]; then
    c green "  PASS  each task container calls Council under its own session (iso-a / iso-b)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  a task container does not name its own session to Council"
    c red "        A=${session_a:-none} (source ${source_a:-none}) B=${session_b:-none}"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - task MCP config is not per task inside the container"
  fi

  # ---- 10. A re-render reaches a container that is already running. ----
  #
  # The agent rewrites the copy once Council vouches for the task's owner (RN-3.1): the copy the
  # container started with carries no credential, the re-render carries the owner's token. A
  # writer that replaced the file by rename would leave this single-file mount on the old inode
  # for good. The owner is planted as Council's answer leaves it (TaskIdentities); asking Council
  # for it is the offline leg's business (17j), not this one's.
  (cd "$repo_root" && uv run python - "$work_link" "$agent_mcp") >"$tmp/rerender.log" 2>&1 <<'PY' || true
import sys
import time
from pathlib import Path

sys.path.insert(0, "services/council-agent/src")
from council_agent.dispatcher import RpcDispatcher  # noqa: E402
from council_agent.task_identity import TaskIdentity  # noqa: E402

work, agent_mcp = Path(sys.argv[1]), Path(sys.argv[2])
dispatcher = RpcDispatcher(work_dir=work, mcp_config_path=str(agent_mcp))
dispatcher._identities._known["iso-a"] = TaskIdentity(  # noqa: SLF001
    token="LEG-OWNER-TOKEN", git_name="Leg Owner", git_email="leg-owner@smoke.local",
    expires_at=time.time() + 3600,
)
if not dispatcher._render_container_mcp("iso-a", worktree=str(work / "task-iso-a")):  # noqa: SLF001
    raise SystemExit("the task's MCP config was not re-rendered")
PY
  local auth_a
  auth_a="$(_iso_exec smoke-claude-iso-a "cat '$agent_mcp'" | _iso_mcp_header Authorization)"
  if [ "$auth_a" = "Bearer LEG-OWNER-TOKEN" ]; then
    c green "  PASS  a re-rendered MCP config reaches the running task container"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  the running container still reads the old MCP config (got: ${auth_a:-nothing})"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - task MCP config re-render invisible to a running container: $(tail -c 160 "$tmp/rerender.log" 2>/dev/null)"
  fi

  # ---- 11. The tree the config names is the tree the hook inside will name. ----
  #
  # The hook hashes `git rev-parse --show-toplevel`, i.e. the stand's physical path INSIDE the
  # container; `pwd -P` there is that path without needing git in the image. It is hashed by the
  # hook program itself (`place tree-id-of-toplevel`), so both halves of the comparison are
  # production code; with no program to ask, the check cannot be staged.
  local stand_a_in tree_cfg tree_in="" tree_resolved="" iso_program
  iso_program="$(smoke_hook_program "$repo_root/scripts/hooks/ai-council-conventions" "$repo_root")"
  stand_a_in="$(_iso_exec smoke-claude-iso-a "cd '$work_link/task-iso-a' && pwd -P")"
  tree_cfg="$(printf '%s' "$cfg_a" | _iso_mcp_header X-AI-Council-Tree)"
  if [ -n "$iso_program" ]; then
    tree_in="$("$iso_program" place tree-id-of-toplevel "$stand_a_in" 2>/dev/null || true)"
    tree_resolved="$("$iso_program" place tree-id-of-toplevel "$work/task-iso-a" 2>/dev/null || true)"
  fi
  if [ -z "$stand_a_in" ] || [ -z "$tree_in" ] || [ "$tree_in" = "$tree_resolved" ]; then
    warn "the tree identity check could not be staged" \
      "the stand's path inside the container ('${stand_a_in:-unread}') was unreadable or equals its host resolution, or no hook program hashed it (${iso_program:-none found}), so the check could not tell the two apart; tree identity is UNVERIFIED"
  elif [ -n "$tree_cfg" ] && [ "$tree_cfg" = "$tree_in" ]; then
    c green "  PASS  the task names the tree its hook computes inside the container ($tree_cfg)"
    PASS=$((PASS + 1))
  else
    c red "  FAIL  the task's MCP config names tree ${tree_cfg:-none}; the hook inside computes $tree_in"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - task tree identity differs from the in-container hook's (host resolution: $tree_resolved)"
  fi

  _iso_cleanup
  return 0
}
