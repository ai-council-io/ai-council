"""The release gate runs the hook tests a second time, under bash 3.2 — the shell macOS runs every hook under.

Gate 2/4 of the release gate calls `run-tests.sh hooks-bash32` right after `run-tests.sh unit`. That leg
takes bash 3.2.57 out of the `bash:3.2` image through `tests/unit/test_hooks/bash_3_2.py` (the
instrument the tests themselves use), puts it first on PATH, and runs `tests/unit/test_hooks` and
the hook integration tests with every `beyond_bash_3_2` test left out. Its first run found five
defects the suite was green on (`knowledge/note/893b15cadd584632b747ce2ec17ed39e`).

Held by EXECUTING a copy of the real script with stand-ins for `uv` and `docker`, as
`test_the_unit_stage_runs_in_parallel.py` does: what is judged is what pytest would receive. That
the PATH really reaches the tests is held from the inside, by
`test_hooks_run_on_bash_3_2.py::test_the_leg_runs_under_the_bash_it_names`.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

from tests.unit.test_hooks.detached_requests import path_without

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts" / "run-tests.sh"

# A stand-in `uv`: the instrument call makes a `bash` (the host's, behind a wrapper: it goes first
# on PATH, so this very script runs under it) and prints its directory (or fails, when
# FAKE_INSTRUMENT_FAILS is set); the pytest call records its arguments, the `bash` its PATH finds,
# and what it was told about the shell.
_FAKE_UV = """#!/usr/bin/env bash
if [ "$2" = "python" ]; then
  [ -n "${FAKE_INSTRUMENT_FAILS:-}" ] && { echo "no image here" >&2; exit 1; }
  mkdir -p "$5/bin" && printf '#!/bin/sh\\nexec /bin/bash "$@"\\n' > "$5/bin/bash" && chmod +x "$5/bin/bash"
  echo "$5/bin"
  exit 0
fi
printf '%s\\n' "$@" > "$FAKE_UV_ARGS"
command -v bash > "$FAKE_UV_PATH"
printf '%s\\n' "${HOOK_TESTS_BASH:-}" > "$FAKE_UV_BASH"
"""


def _stand(tmp_path: Path) -> tuple[Path, Path]:
    """A copy of run-tests.sh in a tree with one hook integration test, and a bin of stand-ins."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts" / "run-tests.sh")
    (tmp_path / "tests" / "integration").mkdir(parents=True)
    (tmp_path / "tests" / "integration" / "test_hooks_example.py").write_text("")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("uv", _FAKE_UV), ("docker", "#!/bin/sh\nexit 0\n")):
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod((bin_dir / name).stat().st_mode | stat.S_IXUSR)
    return tmp_path, bin_dir


def _run(root: Path, path: str, **env: str) -> subprocess.CompletedProcess[str]:
    run_env = {k: v for k, v in os.environ.items() if k not in {"PYTEST_WORKERS", "HOOK_TESTS_BASH"}}
    run_env.update({"PATH": path, "TMPDIR": str(root), "FAKE_UV_ARGS": str(root / "args"),
                    "FAKE_UV_PATH": str(root / "path"), "FAKE_UV_BASH": str(root / "bash"), **env})
    return subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["/bin/bash", str(root / "scripts" / "run-tests.sh"), "hooks-bash32"], cwd=str(root),
        capture_output=True, text=True, timeout=60, check=False, env=run_env,
    )


def test_the_leg_runs_the_hook_tests_on_the_bash_it_took_out(tmp_path: Path) -> None:
    root, bin_dir = _stand(tmp_path)
    proc = _run(root, f"{bin_dir}:{os.environ['PATH']}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    args = (root / "args").read_text().split("\n")[:-1]
    assert args[:2] == ["run", "pytest"], args
    assert "tests/unit/test_hooks" in args and "tests/integration/test_hooks_example.py" in args, args
    assert args[args.index("-m") + 1] == "not beyond_bash_3_2", args
    assert args[args.index("-n") + 1] == "4" and args[args.index("--dist") + 1] == "worksteal", args
    found = Path((root / "path").read_text().strip())
    assert found.parent.parent.name.startswith("ai-council-bash-3.2.") and found.name == "bash", (
        f"the tests' PATH finds {found}, not the bash the instrument made"
    )
    assert (root / "bash").read_text().strip() == "3.2", "the tests are not told they run under 3.2"
    assert not list(root.glob("ai-council-bash-3.2.*")), "the leg left its bash behind"


def test_a_failed_instrument_fails_the_leg(tmp_path: Path) -> None:
    """No bash 3.2 where docker IS present is a broken leg, not a pass."""
    root, bin_dir = _stand(tmp_path)
    proc = _run(root, f"{bin_dir}:{os.environ['PATH']}", FAKE_INSTRUMENT_FAILS="1")
    assert proc.returncode != 0
    assert "FAIL" in proc.stderr and "no image here" in proc.stderr, proc.stderr
    assert not (root / "args").exists(), "pytest ran without bash 3.2"


def test_without_docker_the_leg_says_what_it_did_not_check(tmp_path: Path) -> None:
    root, bin_dir = _stand(tmp_path)
    (bin_dir / "docker").unlink()
    proc = _run(root, f"{bin_dir}:{path_without(frozenset({'docker'}), tmp_path)}")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "NOT checked" in proc.stderr, proc.stderr
    assert not (root / "args").exists()
