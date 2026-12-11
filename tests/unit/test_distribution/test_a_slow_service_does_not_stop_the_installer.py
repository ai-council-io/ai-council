"""A slow service is waited for; a failed stack names its cause and leaves the host services on.

Measured 2026-11-03 on a loaded 8 GB VM (`knowledge/note/f8cef2d56f37446a9390fcfbcf89d4e8`):
Neo4j said `Started.` after 124 s, its healthcheck window is about 80 s, so ``compose up -d`` quit
with ``dependency failed to start: container ai-council-neo4j-1 is unhealthy`` and left the services
behind it Created. ``do_upgrade`` runs under ``set -e``, so it stopped right there: the host services
it had stopped stayed off, and nothing told the operator what to do. Docker went on checking, Neo4j
turned healthy a moment later, and a second ``--upgrade`` passed.

The functions under test are the ones both deploy paths run (`scripts/lib/stack-steps.sh`, shipped as
`lib/stack-steps.sh`), run by bash. Only the outside world is stubbed: ``compose``, ``sleep``,
``systemctl`` and the steps of ``do_upgrade`` around the stack. `deploy-stack.sh` is run whole in
`test_a_deploy_ends_with_the_one_shot_verdict.py`.

What these cannot show is how the real ``docker compose`` behaves; that was measured on the VM.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
INSTALLER = _SCRIPTS / "distribution" / "kit" / "install.sh"
STEPS = _SCRIPTS / "lib" / "stack-steps.sh"
DEPLOY = _SCRIPTS / "deploy-stack.sh"

SLOW = "ai-council-neo4j-1 running starting\nai-council-qdrant-1 running healthy\n"
UNHEALTHY = "ai-council-neo4j-1 running unhealthy\nai-council-qdrant-1 running healthy\n"
HEALTHY = "ai-council-neo4j-1 running healthy\nai-council-qdrant-1 running healthy\n"
NEXT_SLOW = "ai-council-neo4j-1 running healthy\nai-council-graph-service-1 running starting\n"


def _function(text: str, name: str) -> str:
    start = text.index(f"\n{name}() {{\n") + 1
    end = text.index("\n}\n", start) + 3
    return text[start:end]


@dataclass
class _Run:
    returncode: int
    output: str
    calls: list[str]
    settle: int

    @property
    def ups(self) -> list[str]:
        return [c for c in self.calls if c.startswith("up ")]

    @property
    def sleeps(self) -> int:
        return sum(1 for c in self.calls if c == "sleep")


def _stubs(tmp: Path, ups: list[int], rounds: list[str]) -> str:
    """``compose up`` answers ``ups`` in turn and ``compose ps`` answers ``rounds``; the last of each repeats."""
    for i, rc in enumerate(ups):
        (tmp / f"up.{i}").write_text(str(rc))
    for i, rows in enumerate(rounds):
        (tmp / f"ps.{i}").write_text(rows)
    (tmp / "up.n").write_text("0")
    (tmp / "ps.n").write_text("0")
    calls = tmp / "calls"
    calls.write_text("")
    return "\n".join([
        f'note() {{ echo "$*" >> "{calls}"; }}',
        "sleep() { note sleep; }",
        'log() { echo "[install] $1"; }',
        'warn() { echo "[install] WARNING: $1"; }',
        'error() { echo "[install] ERROR: $1"; exit 1; }',
        "compose() {",
        '  local n f; case "$1" in',
        f'    up) n=$(<"{tmp}/up.n"); echo $((n + 1)) > "{tmp}/up.n"; note "$@"',
        f'        f="{tmp}/up.$n"; [[ -f $f ]] || f="{tmp}/up.{len(ups) - 1}"; return "$(<"$f")" ;;',
        f'    ps) n=$(<"{tmp}/ps.n"); echo $((n + 1)) > "{tmp}/ps.n"',
        f'        f="{tmp}/ps.$n"; [[ -f $f ]] || f="{tmp}/ps.{len(rounds) - 1}"; cat "$f" ;;',
        "  esac",
        "}",
    ])


def _bring_up(tmp: Path, ups: list[int], rounds: list[str], settle: int = 600, args: str = "") -> _Run:
    steps = STEPS.read_text(encoding="utf-8")
    script = "\n".join([
        "set -euo pipefail",
        _stubs(tmp, ups, rounds),
        f"STACK_SETTLE_SECONDS={settle}",
        _function(steps, "stack_containers_still_settling"),
        _function(steps, "stack_bring_up"),
        f'stack_bring_up {args} || {{ rc=$?; echo "FAILURE: $STACK_UP_FAILURE"; exit "$rc"; }}',
    ])
    proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False)
    return _Run(proc.returncode, proc.stdout + proc.stderr, (tmp / "calls").read_text().splitlines(), settle)


class TestBringingTheStackUp:
    def test_a_stack_that_comes_up_at_once_is_not_asked_about(self, tmp_path: Path) -> None:
        run = _bring_up(tmp_path, [0], [HEALTHY])

        assert run.returncode == 0, run.output
        assert len(run.ups) == 1
        assert (tmp_path / "ps.n").read_text().strip() == "0"

    def test_a_service_that_is_only_slow_is_waited_for_and_up_runs_again(self, tmp_path: Path) -> None:
        """The measured case: `unhealthy` is where compose quit, and Docker went on checking."""
        run = _bring_up(tmp_path, [1, 0], [UNHEALTHY, UNHEALTHY, HEALTHY], args="--remove-orphans")

        assert run.returncode == 0, run.output
        assert run.ups == ["up -d --remove-orphans", "up -d --remove-orphans"]
        assert "ai-council-neo4j-1" in run.output

    def test_a_healthcheck_still_starting_is_waited_for_too(self, tmp_path: Path) -> None:
        run = _bring_up(tmp_path, [1, 0], [SLOW, HEALTHY])

        assert run.returncode == 0, run.output
        assert len(run.ups) == 2

    def test_each_service_behind_it_gets_its_turn(self, tmp_path: Path) -> None:
        """Neo4j passes, and graph-service behind it then runs out of its own window."""
        run = _bring_up(tmp_path, [1, 1, 0], [UNHEALTHY, HEALTHY, NEXT_SLOW, HEALTHY])

        assert run.returncode == 0, run.output
        assert len(run.ups) == 3

    def test_a_failure_nothing_is_waiting_for_stops_at_once(self, tmp_path: Path) -> None:
        """A port in use, a refused gate, an exited container: no amount of waiting helps."""
        run = _bring_up(tmp_path, [1], [HEALTHY])

        assert run.returncode == 1
        assert len(run.ups) == 1
        assert run.sleeps == 0
        assert "no container is still starting" in run.output

    def test_no_healthcheck_and_a_crash_loop_are_not_what_it_waits_for(self, tmp_path: Path) -> None:
        """Neither has an answer coming: ten minutes of waiting would only hide the error above."""
        rows = "ai-council-nats-1 running \nai-council-graph-service-1 restarting \n"

        run = _bring_up(tmp_path, [1], [rows])

        assert run.returncode == 1
        assert run.sleeps == 0

    def test_a_failure_found_after_the_wait_stops_too(self, tmp_path: Path) -> None:
        run = _bring_up(tmp_path, [1, 1], [SLOW, HEALTHY, HEALTHY])

        assert run.returncode == 1
        assert len(run.ups) == 2
        assert "no container is still starting" in run.output

    def test_a_service_that_never_turns_healthy_is_given_up_on_and_named(self, tmp_path: Path) -> None:
        run = _bring_up(tmp_path, [1], [UNHEALTHY], settle=20)

        assert run.returncode == 1
        assert run.sleeps == 4  # 5, 10, 15, 20 seconds: bounded, not forever
        assert len(run.ups) == 1
        assert "ai-council-neo4j-1 unhealthy" in run.output

    def test_the_bound_is_for_the_whole_climb_not_for_each_service(self, tmp_path: Path) -> None:
        rounds = [UNHEALTHY, HEALTHY, NEXT_SLOW, NEXT_SLOW, NEXT_SLOW]
        run = _bring_up(tmp_path, [1, 1, 0], rounds, settle=10)

        assert run.returncode == 1
        assert run.sleeps == 2

    def test_a_state_compose_could_not_read_is_not_taken_for_nothing_to_wait_for(self, tmp_path: Path) -> None:
        steps = STEPS.read_text(encoding="utf-8")
        script = "\n".join([
            "set -euo pipefail",
            'log() { :; }', "sleep() { :; }",
            'compose() { [[ $1 == up ]] && return 1; return 3; }',
            "STACK_SETTLE_SECONDS=600",
            _function(steps, "stack_containers_still_settling"),
            _function(steps, "stack_bring_up"),
            'stack_bring_up || { echo "FAILURE: $STACK_UP_FAILURE"; exit 1; }',
        ])
        proc = subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=60, check=False)

        assert proc.returncode == 1
        assert "could not be read" in proc.stdout
