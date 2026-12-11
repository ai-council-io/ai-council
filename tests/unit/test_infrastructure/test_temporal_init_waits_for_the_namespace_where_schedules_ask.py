"""`temporal-init` (infrastructure/docker-compose.yml) creates the `ai-council` namespace and then a
schedule in it. It must wait until the namespace is visible where the SCHEDULE call looks for it.

Seen live (open-tree leg, 2026-12-02, three fresh stacks out of four):

    Namespace ai-council successfully registered.
    Temporal namespace ai-council created.
    Error: Namespace ai-council is not found.

`operator namespace describe` reads the store and answers at once; a namespace-scoped call such as
`schedule create` goes through the frontend's namespace cache, which learns a new namespace seconds
later. Waiting on the first and then calling the second failed the container, and a deploy with no
other container still starting stopped there.

The script is taken from the compose file and run as the container runs it (`sh -c`), with a
`temporal` stand-in whose namespace reaches the cache only after a few namespace-scoped calls.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from tests.compose_yaml import load_compose

_COMPOSE = Path(__file__).resolve().parents[3] / "infrastructure" / "docker-compose.yml"

# Records every call; the namespace exists once created, and namespace-scoped calls answer
# "not found" for the first FAKE_CACHE_LAG of them, as the frontend does before its cache refreshes.
_FAKE_TEMPORAL = r"""#!/bin/sh
state="$FAKE_STATE"
echo "$*" >> "$state/calls"
case "$*" in
  *"operator namespace describe -n default"*) exit 0 ;;
  *"operator namespace create"*) touch "$state/ns"; echo "Namespace ai-council successfully registered."; exit 0 ;;
  *"operator namespace describe"*) [ -f "$state/ns" ]; exit $? ;;
  *"--namespace ai-council"*)
    seen=$(cat "$state/scoped" 2>/dev/null || echo 0); seen=$((seen + 1)); echo "$seen" > "$state/scoped"
    if [ ! -f "$state/ns" ] || [ "$seen" -le "${FAKE_CACHE_LAG:-2}" ]; then
      echo "Error: Namespace ai-council is not found." >&2; exit 1
    fi
    case "$*" in
      *"schedule describe"*) exit 1 ;;
      *"schedule create"*) touch "$state/schedule"; exit 0 ;;
      *) exit 0 ;;
    esac ;;
esac
exit 0
"""


def _script() -> str:
    command = load_compose(_COMPOSE)["services"]["temporal-init"]["command"]
    # Compose turns `$$` into `$` before the container sees the text.
    return command[0].replace("$$", "$")


def _run(tmp_path: Path, **env: str) -> tuple[subprocess.CompletedProcess[str], Path]:
    tools, state = tmp_path / "bin", tmp_path / "state"
    tools.mkdir()
    state.mkdir()
    (tools / "temporal").write_text(_FAKE_TEMPORAL)
    (tools / "temporal").chmod(0o755)
    environ = {**os.environ, "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}", "FAKE_STATE": str(state), **env}
    argv = ["sh", "-c", _script()]
    done = subprocess.run(argv, env=environ, capture_output=True, text=True, timeout=120, check=False)
    return done, state


def test_the_schedule_is_created_once_the_namespace_reaches_the_frontend(tmp_path: Path) -> None:
    done, state = _run(tmp_path, FAKE_CACHE_LAG="2")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (state / "schedule").exists(), "the schedule was never created"


def test_a_namespace_visible_at_once_needs_no_wait(tmp_path: Path) -> None:
    done, state = _run(tmp_path, FAKE_CACHE_LAG="0")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (state / "schedule").exists()
