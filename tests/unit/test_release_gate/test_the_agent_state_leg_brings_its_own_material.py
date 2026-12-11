"""Leg 16v asks about a file the smoke analysed, and brings the knowledge its cells deliver.

Until 2026-09-23 the leg asked the hooks about a file of THIS checkout, which the gate does not
analyse (it builds the smoke project from the carried fixture). The gateway had nothing to say,
and cells 1, 3 and 5 declared a skip on every gate run on record — a skip whose condition could
never be false on the gate's own stand. The leg now writes one knowledge entry anchored to a
fixture file before the cells run; these tests pin the two helpers that change rests on.

``_agent_state_seen`` is the other half: once cell 5 hands the first delivery over, the reader's
queue is EMPTY, and the old helper's ``cat "$dir"/*`` failed on the unexpanded glob. Called as
``x="$(...)"`` under the smoke's ``set -euo pipefail``, that ended the whole gate — measured on
the stand, the leg stopped after cell 4. Mutation that turns the first test red: restore the old
``cat "$state_dir/pending-delivery"/* 2>/dev/null`` body.
"""
from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "agent-state-leg.sh"

#: The inline channel `context.sh` prints into, and the knowledge section the wide render keeps
#: bodies within (12 000 less the header's 500-character reserve). The seeded entry must fall
#: between them: over the first so the render is PARKED (cell 3's precondition), under the second
#: so it is carried WHOLE rather than quoted.
INLINE_CHANNEL = 8_000
WHOLE_BODY_CEILING = 12_000 - 500


def _run(tmp_path: Path, body: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        export AI_COUNCIL_STATE_ROOT="{tmp_path / 'root'}"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN $1 — $2"; }}
        source {LEG}
    """) + body)
    return subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin", **(env or {})},
    )


def test_an_empty_queue_does_not_end_the_gate(tmp_path: Path) -> None:
    agent = tmp_path / "agent"
    (agent / "pending-delivery").mkdir(parents=True)
    (tmp_path / "out").write_text("printed\n")

    done = _run(tmp_path, textwrap.dedent(f"""\
        seen="$(_agent_state_seen "{tmp_path / 'out'}" "{agent}")"
        echo "survived: $seen"
    """))

    assert done.returncode == 0, done.stderr
    assert "survived: printed" in done.stdout, (
        f"reading an empty queue ended the script under set -e:\n{done.stdout}{done.stderr}"
    )


def test_a_parked_render_is_read_with_what_was_printed(tmp_path: Path) -> None:
    """The control: the helper still reports what WAS parked, so 'survived' is not 'read nothing'."""
    agent = tmp_path / "agent"
    (agent / "pending-delivery").mkdir(parents=True)
    (agent / "pending-delivery" / "context-abc").write_text("[Knowledge/note] parked text\n")
    (tmp_path / "out").write_text("printed\n")

    done = _run(tmp_path, textwrap.dedent(f"""\
        _agent_state_seen "{tmp_path / 'out'}" "{agent}"
    """))

    assert done.returncode == 0, done.stderr
    assert "printed" in done.stdout
    assert "[Knowledge/note] parked text" in done.stdout


def _fake_curl(tmp_path: Path) -> Path:
    """A curl that records the request and answers like the gateway's create route."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(textwrap.dedent("""\
        #!/bin/bash
        out=""; method="GET"; data=""; url=""; wfmt=""
        while [ $# -gt 0 ]; do
          case "$1" in
            -o) out="$2"; shift 2 ;;
            -X) method="$2"; shift 2 ;;
            -d) data="$2"; shift 2 ;;
            -w) wfmt="$2"; shift 2 ;;
            -H|--max-time) shift 2 ;;
            http*) url="$1"; shift ;;
            *) shift ;;
          esac
        done
        echo "$method $url" >> "$CURL_LOG"
        # Like the real one: the status reaches stdout only when -w asks for it.
        if [ "$method" = "POST" ]; then
          printf '%s' "$data" > "$CURL_BODY"
          printf '%s' "$CURL_ANSWER" > "$out"
          [ -n "$wfmt" ] && printf 201
        else
          [ -n "$out" ] && : > "$out"
          [ -n "$wfmt" ] && printf 200
        fi
        exit 0
    """))
    curl.chmod(0o755)
    return bin_dir


def _seed(tmp_path: Path, answer: dict[str, object], project: str = "p1") -> tuple[str, Path]:
    bin_dir = _fake_curl(tmp_path)
    (tmp_path / "work").mkdir()
    done = _run(tmp_path, textwrap.dedent(f"""\
        BASE="http://gateway.test"
        fqn="$(_agent_state_seed tok "{project}" inventory/models.py "{tmp_path / 'work'}")"
        echo "fqn=[$fqn]"
    """), env={
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "CURL_LOG": str(tmp_path / "curl.log"),
        "CURL_BODY": str(tmp_path / "body.json"),
        "CURL_ANSWER": json.dumps(answer),
    })
    assert done.returncode == 0, done.stderr
    return done.stdout, tmp_path


def test_the_seeded_entry_is_parked_and_carried_whole(tmp_path: Path) -> None:
    stdout, tmp = _seed(tmp_path, {"fqn": "p1::knowledge/note/abc", "linked_count": 1})

    assert "fqn=[p1::knowledge/note/abc]" in stdout, stdout
    sent = json.loads((tmp / "body.json").read_text())
    body = len(sent["content"]) + len(sent["title"])
    assert INLINE_CHANNEL < body <= WHOLE_BODY_CEILING, (
        f"the seeded entry is {body:,} characters with its title: it must exceed the "
        f"{INLINE_CHANNEL:,}-character inline channel (or cell 3 has nothing parked to hand over) "
        f"and fit {WHOLE_BODY_CEILING:,} (or it arrives as a quote, not whole)"
    )
    assert sent["affected_patterns"] == ["inventory/models.py"]
    assert not (tmp / "work" / "seed.reason").exists()


def test_an_entry_that_binds_nothing_is_taken_back_and_named(tmp_path: Path) -> None:
    stdout, tmp = _seed(tmp_path, {"fqn": "p1::knowledge/note/abc", "linked_count": 0})

    assert "fqn=[]" in stdout, "an entry bound to nothing was handed to the cells as material"
    reason = (tmp / "work" / "seed.reason").read_text()
    assert "bound to nothing" in reason and "inventory/models.py" in reason, reason
    calls = (tmp / "curl.log").read_text().splitlines()
    assert any(c.startswith("DELETE ") and c.endswith("/knowledge/p1::knowledge/note/abc") for c in calls), (
        f"the unusable entry was left behind in the project: {calls}"
    )


def test_no_project_means_no_write_and_a_named_reason(tmp_path: Path) -> None:
    stdout, tmp = _seed(tmp_path, {"fqn": "p1::knowledge/note/abc", "linked_count": 1}, project="")

    assert "fqn=[]" in stdout
    assert "no project id" in (tmp / "work" / "seed.reason").read_text()
    assert not (tmp / "curl.log").exists(), "the leg wrote knowledge with no project to write it to"
