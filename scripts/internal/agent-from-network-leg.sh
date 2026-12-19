#!/usr/bin/env bash
# Gate leg 17l — a developer VM installs the agent from the network when Council serves no archive.
#
# NOT an entry point. Sourced by scripts/internal/e2e-smoke.sh, which calls `agent_from_network_leg`
# once and owns the PASS/FAIL counters this file increments, `c`, `warn`, `smoke_curl`, `$BASE` and
# `$SCRIPT_DIR`.
#
# Switch: SMOKE_AGENT_FROM_NETWORK_LEG=0.
#
# ## The promise
#
# A Council built without the agent's runtime archive — the open build — serves the pieces the VM
# builds that runtime from instead (manifest key `from_network`: the agent's wheels, its pinned
# requirements, the runtime recipe). The one-liner the Enrol VM dialog hands out installs the agent
# on a clean Ubuntu with internet from those pieces, and the agent comes online.
#
# ## The world the leg builds
#
#   origin   what an open build's ui image serves under /agent/: the `agent-files` stage of
#            ui/Dockerfile, built from this tree with an EMPTY `agent-runtime` context — the stand's
#            own ui serves the archive, so it cannot be asked. Its manifest must carry `from_network`
#            and no `runtime`, or the leg would be checking the other road; then it is a FAIL
#   gate     a clean VM image on the leg's network and the stand's: serves the origin on :80 (the
#            installer at /install-council-agent.sh, the pieces at /agent/) and carries 50100 / 8090
#            to the stand's agent-gateway and mcp-server, the one origin the installer expects
#            (scripts/internal/vm-stand-in/tcp_forward.py)
#   vm       the same clean image (vm-stand-in/vm.Dockerfile), on a network WITH a route outside: the
#            runtime is built from the internet by the installer. No systemd: vm-stand-in/vm-systemctl
#            starts the installed unit through run_unit.py
#   machine  its own, `POST /vms` as the Enrol VM dialog does, retired on every exit
#
# ## Promises, one marker each
#
#   netagent[installed]     the installer, fetched from the origin, finished, and the runtime it made
#                           current is the bundle the origin's manifest names
#   netagent[agent-online]  Council saw the machine (last_seen_at). Judged only when the first held
#
# ## The knob that turns it red — SMOKE_AGENT_FROM_NETWORK_BREAK
#
#   recipe   the served recipe pins a sha256 for Node that no download matches; the manifest is
#            emitted again over the changed recipe, so the installer takes it whole and the recipe
#            refuses the download, naming its address        -> netagent[installed]
#
# The runtime is built from the internet: claude.ai, nodejs.org, the npm registry, PyPI and GitHub
# must answer from the machine running the gate. When one does not, the recipe names it in the
# install log that the FAIL quotes; the leg does not tell an outage from a defect.
#
# Everything it creates — containers, network, images, the machine, the scratch directory — is
# removed on every exit from the leg.

# shellcheck disable=SC2317  # helpers are called from the leg, not fall-through

# The machine is owned by the shell that runs this leg (smoke-machines.sh) until it is retired.
# shellcheck source=scripts/internal/smoke-machines.sh
source "$SCRIPT_DIR/smoke-machines.sh"

NETAGENT_STAGE_IMAGE="${NETAGENT_STAGE_IMAGE:-ai-council-smoke-netagent-stage:$$}"
NETAGENT_VM_IMAGE="${NETAGENT_VM_IMAGE:-ai-council-smoke-netagent-vm:$$}"

_na_container() {
  local service="$1" names=""
  names=$(docker ps --filter "label=com.docker.compose.service=$service" --format '{{.Names}}' \
    2>/dev/null || true)
  echo "${names%%$'\n'*}"
}

# The origin an open build serves: the agent-files stage with no archive, and the installer at the
# root. Leaves <served>/agent/manifest.json. Every step answers for itself, so the function may be
# called as a condition.
_na_stage_origin() {
  local served="$1" root="$2" log="$3" empty="" cid=""
  empty=$(mktemp -d) || return 1
  if ! docker buildx build --load -q -f "$root/ui/Dockerfile" --target agent-files \
      --build-context "agent-runtime=$empty" -t "$NETAGENT_STAGE_IMAGE" "$root" > "$log" 2>&1; then
    rmdir "$empty"
    return 1
  fi
  rmdir "$empty" || return 1
  mkdir -p "$served/agent" || return 1
  cid=$(docker create "$NETAGENT_STAGE_IMAGE" 2>> "$log") || return 1
  docker cp "$cid:/agent-files/." "$served/agent/" >> "$log" 2>&1 || { docker rm "$cid" >/dev/null 2>&1; return 1; }
  docker rm "$cid" > /dev/null 2>&1 || return 1
  cp "$root/infrastructure/scripts/install-council-agent.sh" "$served/install-council-agent.sh" || return 1
  chmod -R a+rX "$served" || return 1
  return 0
}

# The manifest's source as one word: `network <bundle_id>` when it carries from_network and no
# runtime, otherwise what it carries instead.
_na_manifest_source() {
  python3 - "$1" <<'PY' 2>/dev/null || echo "unreadable"
import json, sys
m = json.load(open(sys.argv[1]))
if "from_network" in m and "runtime" not in m:
    print("network", m["bundle_id"])
else:
    print("other", ",".join(sorted(k for k in ("runtime", "from_network") if k in m)) or "no-source")
PY
}

# The `recipe` knob: a Node sha256 nothing matches, in the recipe the origin serves, and the manifest
# emitted again over it. A knob that finds no pin to break changes nothing, so it refuses.
_na_break_recipe() {
  local agent="$1" root="$2" work=""
  work=$(mktemp -d) || return 1
  tar xzf "$agent/agent-runtime-recipe.tar.gz" -C "$work" || return 1
  grep -q '^NODE_SHA256=' "$work/agent-runtime-recipe/pins.sh" || return 1
  sed -i 's/^NODE_SHA256=.*/NODE_SHA256=0000000000000000000000000000000000000000000000000000000000000000/' \
    "$work/agent-runtime-recipe/pins.sh" || return 1
  python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from pathlib import Path
from _stage_agent_network_source import write_recipe_tarball
write_recipe_tarball(Path(sys.argv[2]), Path(sys.argv[3]))' \
    "$root/scripts" "$work/agent-runtime-recipe" "$agent/agent-runtime-recipe.tar.gz" || return 1
  rm -rf -- "$work"
  python3 "$root/scripts/_emit_agent_manifest.py" --artifact-dir "$agent" --repo-root "$root" \
    > /dev/null 2>&1 || return 1
  return 0
}

# The gate and the VM on a network of the leg's own, which has a route outside; the gate joins the
# stand's network too. Every step answers for itself.
_na_world() {
  local net="$1" gate="$2" vmc="$3" stand_net="$4" served="$5" stand_in="$6"
  docker network create "$net" > /dev/null 2>&1 || return 1
  docker run -d --name "$gate" --network "$net" --network-alias gate \
    -v "$served:/served:ro" -v "$stand_in:/vm-stand-in:ro" "$NETAGENT_VM_IMAGE" sh -c \
    'python3 /vm-stand-in/tcp_forward.py 0.0.0.0:50100=agent-gateway:50100 0.0.0.0:8090=mcp-server:8080 &
     exec python3 -m http.server 80 --bind 0.0.0.0 --directory /served' > /dev/null 2>&1 || return 1
  docker network connect "$stand_net" "$gate" > /dev/null 2>&1 || return 1
  docker run -d --name "$vmc" --hostname smoke-netagent-vm --network "$net" \
    -v "$stand_in:/vm-stand-in:ro" "$NETAGENT_VM_IMAGE" sleep infinity > /dev/null 2>&1 || return 1
  docker exec "$vmc" install -m 0755 /vm-stand-in/vm-systemctl /usr/local/bin/systemctl \
    > /dev/null 2>&1 || return 1
  return 0
}

# The installer the origin serves, run as the Enrol VM one-liner runs it: typed by an ordinary user
# (`ubuntu`, from a home the service user cannot search), under sudo, the script fetched by the
# shell sudo started — so the installer and the recipe see SUDO_USER, as on a real VM. Leaves
# <dir>/install.rc, install.log and installed.txt (the current bundle).
_na_install() {
  local dir="$1" vmc="$2" token="$3" rc=0
  set +e
  # shellcheck disable=SC2016  # expanded by the VM's shells, as in the one-liner
  docker exec -u ubuntu -e "AI_COUNCIL_API_TOKEN=$token" "$vmc" \
    timeout "${SMOKE_AGENT_FROM_NETWORK_INSTALL_S:-1200}" bash -c 'cd ~ && sudo bash -c "installer=\$(curl -fsSL http://gate/install-council-agent.sh) && AI_COUNCIL_API_TOKEN=$AI_COUNCIL_API_TOKEN COUNCIL_HOST=gate COUNCIL_SCHEME=http COUNCIL_MCP_URL=http://gate:8090/mcp SKIP_MTU_FIX=1 bash -c \"\$installer\""' \
    > "$dir/install.log" 2>&1
  rc=$?
  set -e
  echo "$rc" > "$dir/install.rc"
  docker exec "$vmc" cat /opt/ai-council/venv/BUNDLE_ID > "$dir/installed.txt" 2>/dev/null || true
  docker exec "$vmc" cat /var/log/council-agent.log > "$dir/agent.log" 2>/dev/null || true
  return 0
}

# `ok <what>` or `bad <why>`: the installer finished and made current the bundle the origin names.
_na_installed_fact() {
  local dir="$1" want="$2" rc="" got=""
  rc=$(cat "$dir/install.rc" 2>/dev/null || echo "none")
  got=$(tr -d '[:space:]' < "$dir/installed.txt" 2>/dev/null || true)
  if [ "$rc" != "0" ]; then
    echo "bad the installer exited $rc: $(tail -c 500 "$dir/install.log" 2>/dev/null | tr '\n' ' ')"
  elif [ "$got" != "$want" ]; then
    echo "bad the installer exited 0, but the current runtime is '${got:-none}', not the served bundle $want"
  else
    echo "ok bundle $want built from the network and current"
  fi
}

# `ok …` once Council has seen the machine, `bad …` when the wait ran out.
_na_wait_online() {
  local vm_id="$1" out="$2" started="$SECONDS" seen=""
  while :; do
    smoke_curl -s "$BASE/api/v1/vms" > "$out" 2>/dev/null || true
    seen=$(python3 - "$out" "$vm_id" <<'PY' 2>/dev/null || echo "bad GET /vms was not readable"
import json, sys
vms = json.load(open(sys.argv[1])).get("vms", [])
vm = next((v for v in vms if isinstance(v, dict) and v.get("id") == sys.argv[2]), None)
if vm is None:
    print(f"bad machine {sys.argv[2]} is not in GET /vms")
elif int(vm.get("last_seen_at") or 0) > 0:
    print(f"ok machine {sys.argv[2]} last seen at {vm['last_seen_at']}")
else:
    print(f"bad machine {sys.argv[2]} was never seen")
PY
)
    if [[ "$seen" == "ok "* ]] || [ $((SECONDS - started)) -ge "${SMOKE_AGENT_FROM_NETWORK_ONLINE_S:-120}" ]; then
      echo "$seen"
      return 0
    fi
    sleep 3
  done
}

_na_verdict() {
  local marker="$1" promise="$2" fact="$3"
  if [[ "$fact" == "ok "* ]]; then
    c green "  PASS $marker — $promise: ${fact#ok }"
    PASS=$((PASS + 1))
  else
    c red "  FAIL $marker — $promise: ${fact#bad }"
    FAIL=$((FAIL + 1))
    ERRORS="${ERRORS}\n  - $marker: ${fact#bad }"
  fi
}

agent_from_network_leg() {
  if [ "${SMOKE_AGENT_FROM_NETWORK_LEG:-1}" = "0" ]; then
    c yellow "  SKIP  agent-from-network leg (SMOKE_AGENT_FROM_NETWORK_LEG=0) — that a VM installs the agent from the network when Council serves no archive is NOT verified on this run"
    return 0
  fi
  # Initialised, not merely declared: the cleanup below reads every one of them under `set -u`.
  local root="" scratch="" served="" evidence="" ag="" stand_net="" net="" gate="" vmc=""
  local vm_json="" vm_id="" token="" scopes="" source="" bundle="" fact=""
  local knob="${SMOKE_AGENT_FROM_NETWORK_BREAK:-}" stand_in="$SCRIPT_DIR/vm-stand-in"

  # shellcheck disable=SC2317
  _na_cleanup() {
    [ -n "$vmc" ] && { docker rm -f "$vmc" > /dev/null 2>&1 || true; }
    [ -n "$gate" ] && { docker rm -f "$gate" > /dev/null 2>&1 || true; }
    [ -n "$net" ] && { docker network rm "$net" > /dev/null 2>&1 || true; }
    if [ -n "$vm_id" ]; then
      smoke_retire_vm "$vm_id"
      smoke_note_reclaim "vm $vm_id" "$SMOKE_VM_RETIRED"
    fi
    docker image rm "$NETAGENT_STAGE_IMAGE" "$NETAGENT_VM_IMAGE" > /dev/null 2>&1 || true
    if [ -n "$scratch" ]; then rm -rf -- "$scratch"; fi
  }

  ag=$(_na_container agent-gateway)
  if [ -z "$ag" ]; then
    warn "no agent-gateway container on this machine — agent-from-network leg skipped" \
      "the leg reaches the stand through its containers; a VM installed from the network is UNVERIFIED"
    return 0
  fi
  stand_net=$(docker inspect -f '{{range $n, $_ := .NetworkSettings.Networks}}{{$n}} {{end}}' "$ag" \
    2>/dev/null || echo "")
  stand_net="${stand_net%% *}"
  root="$(cd "$SCRIPT_DIR/../.." && pwd)"
  scratch=$(mktemp -d)
  served="$scratch/served"; evidence="$scratch/evidence"
  mkdir -p "$evidence"

  c yellow "  building the origin an open build serves (the agent-files stage, no archive)"
  if ! _na_stage_origin "$served" "$root" "$scratch/stage.log"; then
    c red "  FAIL  the origin of an open build could not be staged: $(tail -c 400 "$scratch/stage.log" 2>/dev/null)"
    FAIL=$((FAIL + 1)); ERRORS="${ERRORS}\n  - agent-from-network: the agent-files stage did not build"
    _na_cleanup; return 0
  fi
  if [ "$knob" = "recipe" ] && ! _na_break_recipe "$served/agent" "$root"; then
    c red "  FAIL  the recipe knob found no Node pin to break — the leg's red would be a claim"
    FAIL=$((FAIL + 1)); ERRORS="${ERRORS}\n  - agent-from-network: the recipe knob changed nothing"
    _na_cleanup; return 0
  fi
  source=$(_na_manifest_source "$served/agent/manifest.json")
  if [[ "$source" != "network "* ]]; then
    c red "  FAIL  the origin's manifest names no network source ($source) — the leg would check the archive road"
    FAIL=$((FAIL + 1)); ERRORS="${ERRORS}\n  - agent-from-network: manifest without from_network ($source)"
    _na_cleanup; return 0
  fi
  bundle="${source#network }"

  # no-security-refresh: a throwaway test VM on Ubuntu (apt, not apk), never shipped or pushed.
  if ! docker build -q -t "$NETAGENT_VM_IMAGE" -f "$stand_in/vm.Dockerfile" "$stand_in" \
      > "$scratch/vm-image.log" 2>&1; then
    warn "the leg's stand-in VM image did not build — agent-from-network leg skipped" \
      "$(tail -c 300 "$scratch/vm-image.log")"
    _na_cleanup; return 0
  fi

  scopes=$(python3 -c 'import json, runpy, sys; print(json.dumps(runpy.run_path(sys.argv[1])["AGENT_SCOPES"]))' \
    "$root/scripts/local_agent.py" 2>/dev/null || echo '["exec","dev_server"]')
  vm_json=$(smoke_curl -s -X POST -H "Content-Type: application/json" "$BASE/api/v1/vms" \
    -d "{\"name\":\"smoke-netagent-vm\",\"scopes\":$scopes,\"expires_days\":1}" || echo "")
  vm_id=$(echo "$vm_json" | python3 -c "import sys,json; print(json.load(sys.stdin)['vm']['id'])" 2>/dev/null || echo "")
  smoke_own_vm "$vm_id" "smoke-netagent-vm"
  token=$(echo "$vm_json" | python3 -c "import sys,json; print(json.load(sys.stdin)['token'])" 2>/dev/null || echo "")
  if [ -z "$vm_id" ] || [ -z "$token" ]; then
    warn "could not enrol the leg's machine — agent-from-network leg skipped" "${vm_json:0:200}"
    _na_cleanup; return 0
  fi

  net="smoke-netagent-$$"; gate="smoke-netagent-gate-$$"; vmc="smoke-netagent-vm-$$"
  if ! _na_world "$net" "$gate" "$vmc" "$stand_net" "$served" "$stand_in"; then
    warn "the leg's network could not be built — agent-from-network leg skipped" \
      "network $net, gate $gate on $stand_net, vm $vmc"
    _na_cleanup; return 0
  fi

  c yellow "  installing the agent on the VM from the network (minutes: the runtime is built there)"
  _na_install "$evidence" "$vmc" "$token"
  fact=$(_na_installed_fact "$evidence" "$bundle")
  _na_verdict "netagent[installed]" "a VM installs the agent from the network" "$fact"
  if [[ "$fact" != "ok "* ]]; then
    c yellow "  netagent[agent-online] was NOT judged: the agent was not installed"
    _na_cleanup; return 0
  fi
  fact=$(_na_wait_online "$vm_id" "$evidence/vms.json")
  _na_verdict "netagent[agent-online]" "the VM's agent came online" "$fact"
  if [[ "$fact" != "ok "* ]]; then
    c yellow "  VM agent log: $(tail -c 600 "$evidence/agent.log" 2>/dev/null | tr '\n' ' ')"
  fi
  _na_cleanup
  return 0
}
