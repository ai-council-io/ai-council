"""The commit-timeline leg must go red when opening a commit breaks.

2026-08-26: on a stand with two repositories, every click in the workspace
commit timeline answered ``repo <other>: commit <sha> does not exist in this
repository`` — ``get_diff`` validated ``commit_sha`` inside its per-repo loop,
so the one repo that legitimately lacks the sha failed the whole response. The
smoke had no assertion on ``/diff`` at all, so nothing in the release gate could
have seen it.

The leg is driven end to end here — a real bash ``source``, the real function —
with only the TRANSPORT replaced. The scripted ``curl`` does not invent an
answer: it runs the REAL ``council_agent.handlers.get_diff`` against the REAL
git stand and maps its outcome the way the product does (error -> 503 with the
sentence, success -> 200 with the file list). A fixture that answered from this
file's own idea of a diff would assert on the author's belief, which is the
belief that was wrong.

The mutation that reddens it is RUN here, in
``test_the_leg_goes_red_when_the_per_repo_skip_is_dropped``: drop the
``COMMIT_NOT_IN_REPO`` skip and the two "opens from the timeline" assertions
fail. Until 2026-09-09 this paragraph named that test and the test did not
exist — the leg's red had never been seen, which makes "it would catch a
regression" a claim rather than a check.
"""
from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "commit-timeline-leg.sh"

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Smoke", "GIT_AUTHOR_EMAIL": "smoke@test",
    "GIT_COMMITTER_NAME": "Smoke", "GIT_COMMITTER_EMAIL": "smoke@test",
    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
}

#: Stands in for the whole HTTP path: runs the real handler, maps its outcome
#: the way task-workspace-service + api-gateway do.
_RESPONDER = r'''
import asyncio, json, os, sys
from pathlib import Path
from ai_council_proto.ai_council.agent.v1 import GetDiffRequest
import council_agent.handlers.get_diff as gd
from council_agent.handlers.get_diff import get_diff

if os.environ.get("MUTATE_DROP_SKIP") == "1":
    # THE mutation this file's docstring names, reproduced without touching the
    # source. It must break ONE side of a comparison, not both: rebinding
    # `gd.COMMIT_NOT_IN_REPO` moves the producer AND the caller together, the
    # skip still fires, and the leg stays green — measured, and exactly the
    # "a mutation that fails to break the thing proves nothing" trap.
    #
    # So the PRODUCER is wrapped instead: `_diff_one_repo` reports the miss
    # under a different name, the caller's skip no longer matches, and the repo
    # that legitimately lacks the sha fails the whole response — the 2026-08-26
    # defect exactly.
    _real_one = gd._diff_one_repo
    async def _mutated(*a, **kw):
        part, err = await _real_one(*a, **kw)
        return (part, "__mutated_never_matches__") if err == gd.COMMIT_NOT_IN_REPO else (part, err)
    gd._diff_one_repo = _mutated

stands, task_id, sha, out_path = sys.argv[1:5]
out = asyncio.run(get_diff(
    GetDiffRequest(task_id=task_id, commit_sha=sha), work_dir=Path(stands),
))
if out.error:
    # An agent-side failure becomes UNAVAILABLE, then 503 with the sentence.
    body, code = json.dumps({"detail": out.error}), "503"
else:
    body, code = json.dumps({
        "files": [{"path": f.path} for f in out.response.files],
        "files_changed": out.response.files_changed,
    }), "200"
# Through a FILE, never stdout: the handler carries a structlog logger that
# writes there too, and one log line in the middle of the body makes the leg
# read `<unparsable>` — measured, and already recorded for leg 16c.
Path(out_path).write_text(body + "\n" + code + "\n")
'''


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(  # noqa: S603
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env={**os.environ, **_GIT_ENV},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _stand(tmp_path: Path, *, repos: tuple[str, ...] = ("api", "web")) -> Path:
    """A container stand: ``task-t1/<repo>`` per name, each with one commit."""
    stands = tmp_path / "stands"
    stand = stands / "task-t1"
    for name in repos:
        repo = stand / name
        repo.mkdir(parents=True)
        _git(repo, "init", "--initial-branch=main")
        (repo / f"{name}.md").write_text(f"{name}\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-m", f"{name}: initial")
    return stands


def _run(
    tmp_path: Path, stands: Path, *,
    dead_transport: bool = False, drop_skip: bool = False,
) -> str:
    """Source the real leg with a scripted transport; return its output.

    `drop_skip` arms the mutation in the RESPONDER's process rather than editing
    `get_diff.py`: several sessions share this checkout, and a test that rewrites
    a production file mid-run would break whatever else is reading it.
    """
    responder = tmp_path / "responder.py"
    answer = tmp_path / "answer.txt"
    noise = tmp_path / "responder.log"
    dead = "1" if dead_transport else "0"
    responder.write_text(_RESPONDER)
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -uo pipefail
        BASE=http://stub
        AUTH="Authorization: Bearer stub"
        PASS=0; FAIL=0; ERRORS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN: $*"; }}
        assert_status() {{
          if [ "$2" = "$3" ]; then echo "  PASS  $1"; PASS=$((PASS+1));
          else echo "  FAIL  $1 (want $2 got $3): $4"; FAIL=$((FAIL+1)); fi
        }}
        assert_json() {{
          local got
          local prog="import sys,json;d=json.load(sys.stdin);print($2)"
          got=$(echo "$4" | python3 -c "$prog" 2>/dev/null || echo "<unparsable>")
          if [ "$got" = "$3" ]; then echo "  PASS  $1"; PASS=$((PASS+1));
          else echo "  FAIL  $1 (want $3 got $got)"; FAIL=$((FAIL+1)); fi
        }}
        # The transport, and ONLY the transport. The body comes from the real
        # handler run against the real stand.
        curl() {{
          local url=""
          for a in "$@"; do case "$a" in http*) url="$a" ;; esac; done
          local sha="${{url##*commit_sha=}}"
          if [ "{dead}" = "1" ]; then return 7; fi
          ( cd {REPO} && uv run python {responder} {stands} t1 "$sha" {answer} ) >>{noise} 2>&1
          cat {answer} 2>/dev/null || echo "RESPONDER-DIED"
        }}
        # The smoke defines this before it sources any leg. Here is the minimal shape
        # the leg depends on: it adds the admin header the call sites no longer pass.
        # The retry it wraps has its own gate
        # (test_every_authenticated_call_survives_the_token_dying.py), so a stand-in
        # that only carries the header is honest rather than lazy.
        smoke_curl() {{ curl -H "$AUTH" "$@"; }}
        source {LEG}
        commit_timeline_leg t1 {stands} || true
        echo "TOTALS pass=$PASS fail=$FAIL"
    """))
    proc = subprocess.run(  # noqa: S603
        ["bash", str(driver)], capture_output=True, text=True,
        timeout=600, check=False,
        env={**os.environ, "MUTATE_DROP_SKIP": "1" if drop_skip else "0"},
    )
    # The responder's own output is folded in: when it dies, the reason must be
    # in the failure the reader sees, not in a file nobody opens.
    died = noise.read_text() if noise.exists() else ""
    return proc.stdout + proc.stderr + ("\n--- responder ---\n" + died if died else "")


class TestTheLegReadsTheProduct:
    def test_a_healthy_handler_passes_every_assertion(
        self, tmp_path: Path,
    ) -> None:
        out = _run(tmp_path, _stand(tmp_path))

        assert "TOTALS pass=6 fail=0" in out, out
        # Named individually, so a future change that loses one is visible
        # rather than merely shifting a total.
        assert "a commit in the second repo opens from the timeline" in out
        assert "a commit in the first repo opens from the timeline" in out
        assert "the refusal names the real cause" in out

    def test_the_leg_goes_red_when_the_per_repo_skip_is_dropped(
        self, tmp_path: Path,
    ) -> None:
        """The mutation this file's docstring names, actually run.

        Until 2026-09-09 the docstring promised this test BY NAME and no such
        test existed — the four that did cover the leg honestly, but nothing had
        ever shown it going red, so "the leg would catch a regression" was a
        claim rather than a check. Found by a neighbouring session reading the
        docstring against the file.

        The defect reproduced: `get_diff` skips a repo that legitimately lacks
        the sha. Drop that skip and the one repo without it fails the whole
        response, so opening a commit that lives in the OTHER repo answers 503
        instead of 200 — which is what every click did on the two-repo stand.
        """
        out = _run(tmp_path, _stand(tmp_path), drop_skip=True)

        # The two assertions the docstring names, and they must fail BY NAME:
        # a total alone would not say which half of the leg noticed.
        assert "FAIL  a commit in the second repo opens from the timeline" in out, out
        assert "FAIL  a commit in the first repo opens from the timeline" in out, out
        assert "TOTALS pass=6 fail=0" not in out, out

    def test_a_dead_transport_voids_the_refusal_instead_of_passing_it(
        self, tmp_path: Path,
    ) -> None:
        """`!= 200` is not a refusal — an unreachable gateway answers with nothing.

        Without a row whose correct answer is known before the run, "no answer"
        and "the product refused" leave the same trace, so the leg would be
        greenest exactly where it measured nothing. The control makes a broken
        INSTRUMENT distinguishable from a broken SUBJECT (`47`, 2026-08-26).
        """
        out = _run(tmp_path, _stand(tmp_path), dead_transport=True)

        assert "the refusal below is UNVERIFIED" in out, out
        # And it must NOT have printed the reassuring line.
        assert "a commit no repository owns is refused" not in out
        assert "TOTALS pass=0" in out, out

    def test_a_single_repo_stand_is_a_declared_skip(
        self, tmp_path: Path,
    ) -> None:
        """Not a silent pass: the leg must say what went unverified.

        On a one-repo stand the broken handler and the fixed one answer
        identically, so a leg that quietly passed there would be reporting a
        check it never made.
        """
        out = _run(tmp_path, _stand(tmp_path, repos=("api",)))

        assert "no two-repo stand" in out
        assert "is NOT verified" in out
        assert "TOTALS pass=0 fail=0" in out, out

    def test_the_switch_says_what_it_switched_off(self, tmp_path: Path) -> None:
        stands = _stand(tmp_path)
        env_out = subprocess.run(  # noqa: S603
            ["bash", "-c",
             f'SMOKE_TIMELINE_LEG=0 bash -c \'set -uo pipefail; '
             f'warn() {{ echo "WARN: $*"; }}; source {LEG}; '
             f'commit_timeline_leg t1 {stands}\''],
            capture_output=True, text=True, timeout=60, check=False,
        )
        out = env_out.stdout + env_out.stderr

        assert "switched off" in out
        assert "NOT verified" in out
