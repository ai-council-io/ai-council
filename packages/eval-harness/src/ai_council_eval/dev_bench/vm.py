"""The series' VM through `multipass` (`series.Machine`): restore and check, the agent as a service, the stream
and the transcripts back, commit and bundle — and the Council stand on this host that B's calls reach (`stand`).
`MultipassEvaluation` is the same VM judging what a series accepted (`evaluation.EvaluationMachine`).

Every step runs a short `multipass exec` — never one that lasts as long as the agent: a dropped exec must not
take the work down, and a long exec from a background host command was once killed with everything around it
(2026-10-29, the mutation run of #54280). The agent runs as a transient systemd service in the VM:

- as `dev` through a login shell, so `.kc-bench-env` (proxy, offline Maven, Kiota) is what the agent works in;
- its prompt on stdin and its stream to `/var/lib/kc-bench/runs/<ticket>/`, a directory only root reads — the
  agent sees neither its prompts nor its streams; systemd opens both files before it drops to `dev`;
- bounded by `RuntimeMaxSec`; a service that ended well is unloaded by systemd, one that failed stays `failed`
  with its `Result` and `ExecMainStatus`, read once and then reset;
- never started over another: the VM refuses a call whose service still runs or whose stream is already written,
  so a host that lost track of a call can follow it but cannot stop it or overwrite its record;
- never restarted from outside: `RefuseManualStop=yes` refuses `systemctl restart`/`stop` (needrestart's road —
  2026-10-30, unattended-upgrades restarted series B's call 27 minutes in and a second agent began on the first
  one's half-done tree), and the stream is appended, never rewritten from its start. To stop a call on purpose:
  `systemctl kill`. The series reads two sessions in one stream as a restarted call.

Files cross the boundary through `/tmp` in the VM and a host directory the multipass snap can reach (under
`$HOME`, not hidden). `.claude/` in the tree — the client's own state, should it write one — is never committed;
it goes, with the client's memory, into the agent-state archive `accept` saves, and comes back with it when a
restore came between two tasks (`position`, `restore_agent_state`).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_council_shared.subprocess_reap import reaped

from ai_council_eval.dev_bench.evaluation import EvalTask
from ai_council_eval.dev_bench.series import AGENT_STATE, AgentCall, CallEnd, Prepared

RUNS = "/var/lib/kc-bench/runs"
DEV_HOME = "/home/dev"
#: The owner's token for the client, as systemd reads it for a call's service: root only, never in a snapshot
#: (a restore takes it away, and `prepare` and `start_call` write it again from the host's file).
TOKEN_ENV = "/etc/kc-bench/claude.env"
EVAL = "/opt/kc-bench/eval"
EVAL_OUT = "/home/dev/kc-bench-eval"
#: One task's evaluation: an offline build of the changed modules and the distribution, then two test runs.
EVAL_MAX_S = 10_800
EVAL_POLL_S = 15.0
#: Commands the series runs are short; the longest is restoring a snapshot of an 80 GB disk.
STEP_TIMEOUT_S = 900.0
#: The containers of the Council stand on this host (`docker compose`: `ai-council-<service>-<n>`).
STAND_PREFIX = "ai-council-"
_RUNNING = frozenset({"active", "activating", "deactivating", "reloading"})


class MachineError(Exception):
    """A step in the VM failed; the message carries the command's own words."""


#: The client's environment beyond its flags, the same in both variants. By default `claude -p` stops the agent's
#: background tasks ten minutes after its last turn (CLI 2.1.312, its own words: «Background tasks still running 10m
#: after the last turn …; stopping them. Set CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 to wait indefinitely.») — series
#: A's task 5 lost the review it had started that way (2026-11-03). 0 waits for them; `RuntimeMaxSec` still bounds
#: the call.
CLIENT_ENV = (("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS", "0"),)


def claude_argv(call: AgentCall) -> list[str]:
    """The client as both variants run it; the prompt arrives on stdin."""
    argv = [call.claude_bin, "-p", "--model", call.model, "--effort", call.effort, "--output-format", "stream-json",
            "--verbose", "--permission-mode", "bypassPermissions"]
    return [*argv, "--resume", call.resume] if call.resume else argv


def client_command(call: AgentCall) -> list[str]:
    """What the call's service runs: the client in its environment (`CLIENT_ENV`)."""
    return ["env", *(f"{name}={value}" for name, value in CLIENT_ENV), *claude_argv(call)]


def call_end_of(answer: str) -> CallEnd | None:
    """Read `_STATE`'s answer: None while the service runs."""
    state, _, rest = answer.strip().partition(" ")
    if state in _RUNNING:
        return None
    if state == "failed":
        result, _, status = rest.partition(" ")
        return CallEnd(result=result or "unknown", status=int(status) if status.lstrip("-").isdigit() else -1)
    return CallEnd(result="success", status=0)


def transcripts_dir(tree: str) -> str:
    """The client's project directory for a working directory, as Claude Code names it."""
    return tree.replace("/", "-")


_START = r"""
set -euo pipefail
unit=$1 dir=$2 n=$3 max=$4 tree=$5; shift 5
state=$(systemctl is-active "$unit" 2>/dev/null || true)
case $state in
  active|activating|deactivating|reloading)
    echo "$unit is $state: call $n is the agent's work in progress; follow it, never start it again" >&2
    exit 3 ;;
esac
if [ -e "$dir/call-$n.ndjson" ]; then
  echo "$dir/call-$n.ndjson is already written: call $n has run, and its stream is its record" >&2
  exit 3
fi
install -d -m 700 /var/lib/kc-bench/runs "$dir"
install -m 600 "/tmp/$unit.prompt" "$dir/prompt-$n.md"
rm -f "/tmp/$unit.prompt"
systemctl reset-failed "$unit" 2>/dev/null || true
systemd-run --quiet --unit "$unit" --uid dev --gid dev -p RuntimeMaxSec="$max" -p WorkingDirectory="$tree" \
  -p RefuseManualStop=yes -p EnvironmentFile=-/etc/kc-bench/claude.env \
  -p StandardInput=file:"$dir/prompt-$n.md" -p StandardOutput=append:"$dir/call-$n.ndjson" \
  -p StandardError=append:"$dir/call-$n.err" /bin/bash -lc 'exec "$0" "$@"' "$@"
"""

# The token arrives on stdin, never on a command line; written whole or not at all.
_TOKEN = r"""
set -euo pipefail
umask 077
install -d -m 755 /etc/kc-bench
cat > /etc/kc-bench/claude.env.new
mv -f /etc/kc-bench/claude.env.new /etc/kc-bench/claude.env
"""

_STATE = r"""
unit=$1
state=$(systemctl is-active "$unit" 2>/dev/null || true)
if [ "$state" = failed ]; then
  echo "failed $(systemctl show -p Result --value "$unit") $(systemctl show -p ExecMainStatus --value "$unit")"
  systemctl reset-failed "$unit" 2>/dev/null || true
else
  echo "${state:-inactive}"
fi
"""

_OUT = r"""
set -euo pipefail
src=$1 dst=$2
install -m 644 "$src" "$dst"
"""

_TRANSCRIPTS = r"""
set -euo pipefail
name=$1 dst=$2
if [ -d "/home/dev/.claude/projects/$name" ]; then
  tar -C /home/dev/.claude/projects -czf "$dst" -- "./$name"
else
  tar -czf "$dst" -T /dev/null
fi
chmod 644 "$dst"
"""

_COMMIT = r"""
set -euo pipefail
cd "$1"
if [ -n "$(git status --porcelain --untracked-files=all -- . ':(exclude).claude')" ]; then
  git add -A -- . ':(exclude).claude'
  git -c user.name=bench -c user.email=bench@bench.invalid commit -q -m "$2"
fi
git rev-parse HEAD
"""

_EVAL_START = r"""
set -euo pipefail
unit=$1 tree=$2 commit=$3 ticket=$4 base=$5 start=$6
install -d -m 755 /var/lib/kc-bench/runs
case $(systemctl is-active "$unit" 2>/dev/null || true) in
  active|activating|deactivating|reloading)
    echo "$unit is still running: an evaluation is never started over another" >&2
    exit 3 ;;
esac
systemctl reset-failed "$unit" 2>/dev/null || true
systemd-run --quiet --unit "$unit" --uid dev --gid dev -p RuntimeMaxSec=10800 -p WorkingDirectory="$tree" \
  -p RefuseManualStop=yes -p StandardOutput=append:"/var/lib/kc-bench/runs/$unit.log" \
  -p StandardError=append:"/var/lib/kc-bench/runs/$unit.log" \
  /bin/bash -lc 'exec bash /opt/kc-bench/eval/evaluate.sh "$@"' evaluate \
  "$tree" "$commit" "/opt/kc-bench/eval/$ticket" "/home/dev/kc-bench-eval/$ticket" "$base" "$start"
"""

_EVAL_OUT = r"""
set -euo pipefail
src=$1 dst=$2
tar -C "$src" -czf "$dst" .
chmod 644 "$dst"
"""

_CHECK = r"""
set -uo pipefail
bash /opt/kc-bench/check.sh "$@"
"""

# The tree at the accepted result of the task before, after a restore put it at the base: the bundle is fetched
# (`load_bundle`), the branch moved to the commit (`reset --hard` fails on a commit the tree does not have).
# Refused when anything is left in the tree — a restore leaves it clean; `.claude/` is the client's state, never
# committed, never in the way.
_POSITION = r"""
set -euo pipefail
tree=$1 commit=$2
git -C "$tree" reset -q --hard "$commit"
left=$(git -C "$tree" status --porcelain --untracked-files=all -- . ':(exclude).claude')
if [ -n "$left" ]; then
  echo "the tree at $commit holds what no accepted result has: $left" >&2
  exit 3
fi
git -C "$tree" rev-parse HEAD
"""

# What the agent keeps outside git: the client's project directory (memory/ and sessions), the user's
# CLAUDE.md, and the tree's .claude/. Nothing else of $HOME: the snapshot's own settings stay the snapshot's.
_AGENT_STATE = r"""
set -euo pipefail
home=$1 name=$2 tree=$3 dst=$4
cd "$home"
paths=()
[ -d ".claude/projects/$name" ] && paths+=(".claude/projects/$name")
[ -f ".claude/CLAUDE.md" ] && paths+=(".claude/CLAUDE.md")
rel=${tree#"$home"/}
[ -d "$rel/.claude" ] && paths+=("$rel/.claude")
tar -czf "$dst" --files-from=/dev/null ${paths[@]+"${paths[@]}"}
chmod 644 "$dst"
"""

# An agent-state archive back under $HOME, or a transcripts archive under $HOME/.claude/projects.
_RESTORE_STATE = r"""
set -euo pipefail
home=$1 under=$2 archive=$3
mkdir -p "$home/$under"
tar -C "$home/$under" -xzf "$archive"
"""


async def run_host(*argv: str, stdin: bytes = b"", env: dict[str, str] | None = None,
                   timeout_s: float = STEP_TIMEOUT_S) -> str:
    """A command on this host: its stdout, or `MachineError` with the end of what it said."""
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=None if env is None else {**os.environ, **env})
    async with reaped(proc):
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout_s)
    if proc.returncode:
        said = (err.decode().strip() or out.decode().strip())[-2_000:]
        msg = f"{' '.join(argv[:4])} … failed ({proc.returncode}): {said}"
        raise MachineError(msg)
    return out.decode()


async def read_stand(run: Callable[..., Awaitable[str]] = run_host) -> dict[str, Any]:
    """The Council stand B's hooks and MCP reach, as this host runs it: each running container named
    `ai-council-*` and the image it runs — a service rebuilt is a new image. A Docker that does not answer
    leaves the stand unread, with why: the call is not held for it, and unread is not unmoved."""
    try:
        ids = (await run("docker", "ps", "-q", "--filter", f"name={STAND_PREFIX}")).split()
        out = await run("docker", "inspect", "--format", "{{.Name}}\t{{.Image}}", *ids) if ids else ""
    except MachineError as error:
        return {"unread": str(error)}
    return {"images": dict(line.lstrip("/").split("\t", 1) for line in out.splitlines() if "\t" in line)}


@dataclass(frozen=True)
class MultipassMachine:
    vm: str
    kit: Path
    tree: str
    timeout_s: float = STEP_TIMEOUT_S
    #: The owner's `claude setup-token` token on the host; None when the owner logs in inside the VM.
    token_file: Path | None = None

    async def _run(self, *argv: str, stdin: bytes = b"", env: dict[str, str] | None = None) -> str:
        return await run_host(*argv, stdin=stdin, env=env, timeout_s=self.timeout_s)

    async def _root(self, script: str, *args: str) -> str:
        return await self._run("multipass", "exec", self.vm, "--", "sudo", "bash", "-s", "--", *args,
                               stdin=script.encode())

    async def _dev(self, script: str, *args: str) -> str:
        return await self._run("multipass", "exec", self.vm, "--", "sudo", "-u", "dev", "-H", "bash", "-ls", "--",
                               *args, stdin=script.encode())

    async def _pull(self, vm_path: str, to: Path) -> None:
        await self._run("multipass", "transfer", f"{self.vm}:{vm_path}", str(to))
        await self._root('rm -f "$1"', vm_path)

    async def stand(self) -> dict[str, Any]:
        return await read_stand(self._run)

    async def prepare(self, snapshot: str, council: bool) -> Prepared:
        # Stopped already, or never started: the restore below says whether the VM is there at all.
        with contextlib.suppress(MachineError):
            await self._run("multipass", "stop", self.vm)
        await self._run("multipass", "restore", "--destructive", f"{self.vm}.{snapshot}")
        await self._run("multipass", "start", self.vm)
        await self._install_token()
        check = await self._root(_CHECK, *(["--council"] if council else []))
        manifest = json.loads(await self._root("cat /etc/kc-bench/manifest.json"))
        b = json.loads(await self._root("cat /etc/kc-bench/b.json")) if council else {}
        version = (await self._dev("claude --version")).strip()
        return Prepared(manifest=manifest, claude_version=version, b=b, check=check)

    async def _install_token(self) -> None:
        """The owner's token into the root-only file a call's service reads; nothing when the owner logs in."""
        if self.token_file is None:
            return
        token = self.token_file.read_text(encoding="utf-8").strip()
        await self._run("multipass", "exec", self.vm, "--", "sudo", "bash", "-c", _TOKEN,
                        stdin=f"CLAUDE_CODE_OAUTH_TOKEN={token}\n".encode())

    async def start_call(self, call: AgentCall) -> None:
        await self._install_token()
        await self._run("multipass", "transfer", str(call.prompt), f"{self.vm}:/tmp/{call.unit}.prompt")
        await self._root(_START, call.unit, f"{RUNS}/{call.ticket}", str(call.n), str(call.max_s), call.tree,
                         *client_command(call))

    async def call_end(self, call: AgentCall) -> CallEnd | None:
        return call_end_of(await self._root(_STATE, call.unit))

    async def fetch_stream(self, call: AgentCall, to: Path) -> None:
        for suffix, local in (("ndjson", to), ("err", to.with_suffix(".err"))):
            tmp = f"/tmp/{call.unit}.{suffix}"
            await self._root(_OUT, f"{RUNS}/{call.ticket}/call-{call.n}.{suffix}", tmp)
            await self._pull(tmp, local)

    async def fetch_transcripts(self, to: Path) -> None:
        tmp = "/tmp/kc-bench-transcripts.tgz"
        await self._root(_TRANSCRIPTS, transcripts_dir(self.tree), tmp)
        await self._pull(tmp, to)

    async def commit(self, message: str) -> str:
        return (await self._dev(_COMMIT, self.tree, message)).strip().splitlines()[-1]

    async def bundle(self, to: Path) -> str:
        out = await self._run("bash", str(self.kit / "make-reference-vm.sh"), "accepted", str(to),
                              env={"KC_VM": self.vm})
        return out.strip().splitlines()[-1]

    async def diff(self, older: str, newer: str) -> str:
        return await self._dev('git -C "$1" diff --no-color "$2" "$3"', self.tree, older, newer)

    async def _push(self, local: Path, vm_path: str, mode: str = "644") -> None:
        tmp = f"/tmp/kc-bench-push-{local.name}"
        await self._run("multipass", "transfer", str(local), f"{self.vm}:{tmp}")
        await self._root('install -D -m "$3" "$1" "$2" && rm -f "$1"', tmp, vm_path, mode)

    async def put_material(self, source: Path, vm_path: str) -> None:
        """A task's material at its path beside the tree: root's file, world-readable, so the agent reads it."""
        await self._push(source, vm_path, "644")

    async def load_bundle(self, bundle: Path) -> None:
        """The series' last bundle into the tree: every accepted commit becomes reachable."""
        await self._push(bundle, "/tmp/kc-bench-series.bundle")
        await self._dev('git -C "$1" fetch -q "$2" "+HEAD:refs/kc-bench/series"', self.tree,
                        "/tmp/kc-bench-series.bundle")

    async def position(self, commit: str) -> None:
        await self._dev(_POSITION, self.tree, commit)

    async def save_agent_state(self, to: Path) -> None:
        tmp = "/tmp/kc-bench-agent-state.tgz"
        await self._dev(_AGENT_STATE, DEV_HOME, transcripts_dir(self.tree), self.tree, tmp)
        await self._pull(tmp, to)

    async def restore_agent_state(self, archive: Path, kind: str) -> None:
        tmp = "/tmp/kc-bench-agent-state-in.tgz"
        await self._push(archive, tmp)
        await self._dev(_RESTORE_STATE, DEV_HOME, "" if kind == AGENT_STATE else ".claude/projects", tmp)
        await self._root('rm -f "$1"', tmp)


class MultipassEvaluation(MultipassMachine):
    """The same VM judging what a series accepted (`evaluation.EvaluationMachine`), kept apart from the agent's
    calls — the other half of what a series asks of the VM."""

    async def evaluate_task(self, task: EvalTask, to: Path) -> None:
        """The kit's `evaluate.sh` for one task at its commit, as a service; its archive back to the host."""
        files = json.loads((task.task_dir / "task.json").read_text(encoding="utf-8"))["hidden"]["files"]
        await self._push(self.kit / "evaluate.sh", f"{EVAL}/evaluate.sh", "755")
        await self._push(task.task_dir / "task.json", f"{EVAL}/{task.ticket}/task.json")
        for name in files:
            await self._push(task.hidden_dir / name, f"{EVAL}/{task.ticket}/{name}")
        unit = f"kc-bench-eval-{task.ticket}"
        await self._root(_EVAL_START, unit, self.tree, task.commit, task.ticket, task.base, task.start)
        waited = 0.0
        while (end := call_end_of(await self._root(_STATE, unit))) is None:
            if waited >= EVAL_MAX_S + 600:
                msg = f"{unit} is still running after {waited:.0f} s"
                raise MachineError(msg)
            await asyncio.sleep(EVAL_POLL_S)
            waited += EVAL_POLL_S
        if not end.ok:
            log = await self._root('tail -n 40 "$1" 2>/dev/null || true', f"{RUNS}/{unit}.log")
            msg = f"{unit} ended {end.result} (status {end.status}): {log.strip()}"
            raise MachineError(msg)
        tmp = f"/tmp/{unit}.tgz"
        await self._root(_EVAL_OUT, f"{EVAL_OUT}/{task.ticket}", tmp)
        await self._pull(tmp, to)
