"""Smoke leg 16zc, driven offline: seen PASS on a client that carries the endpoint's word, and
seen RED on one that does not (ADR-166).

The leg runs the host worker's own `agent_runner.run_agent` against the recording stand-in of 16zb;
only the `claude` binary is scripted here (`scripted_answering_client.py`), so the stand-in, the
worker's argv and its stream reader are all the real ones.

Why a separate input from the live review leg: on Anthropic's API the endpoint names exactly the
model asked for, so a worker reading the request's echo would pass 16y. Here the stand-in answers
as another model, and a client that echoes the request into `message.model` is the broken
version — it must turn `answered-by[names-the-gateways-model]` red.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "answered-by-leg.sh"
CLIENT = Path(__file__).with_name("scripted_answering_client.py")

_OWN = {"SMOKE_CLAUDE_BIN", "SMOKE_ANSWERED_BY_TIMEOUT"}


@pytest.fixture
def client(tmp_path: Path) -> Path:
    wrapper = tmp_path / "claude"
    wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{CLIENT}" "$@"\n', encoding="utf-8")
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    return wrapper


def _run(binary: Path | str, *, env: dict[str, str] | None = None) -> str:
    """Source the real leg under the smoke's own shell options; return what it printed."""
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        source {LEG}
        answered_by_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {
        key: value for key, value in os.environ.items()
        if key not in _OWN and not key.startswith("ANSWERING_CLIENT_")
    }
    environment.update({"SMOKE_CLAUDE_BIN": str(binary), "SMOKE_ANSWERED_BY_TIMEOUT": "120"})
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=400, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_a_client_carrying_the_endpoints_word_passes_both(client: Path) -> None:
    """The control: without it, the red below could come from a leg that fails always."""
    out = _run(client)

    assert "PASS  answered-by[names-the-gateways-model]" in out, out
    assert "PASS  answered-by[agrees-when-the-gateway-agrees]" in out, out
    assert "TOTALS pass=2 fail=0 warn=0" in out, out
    assert "exit=0" in out, out


def test_a_client_echoing_the_request_fails_the_gateway_marker(client: Path) -> None:
    """The broken version: it reports the model ASKED for, which is what the review is signed
    with anyway — so every gateway mismatch would vanish, and only this input shows it."""
    out = _run(client, env={"ANSWERING_CLIENT_ECHOES_REQUEST": "1"})

    assert "FAIL  answered-by[names-the-gateways-model]" in out, out
    assert '["claude-sonnet-5"]' in out, "the red names what the worker reported"
    # The control arm cannot tell the two apart — which is exactly why the first arm exists.
    assert "PASS  answered-by[agrees-when-the-gateway-agrees]" in out, out
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_client_that_names_nobody_fails_both(client: Path) -> None:
    out = _run(client, env={"ANSWERING_CLIENT_SILENT": "1"})

    assert "FAIL  answered-by[names-the-gateways-model]" in out, out
    assert "FAIL  answered-by[agrees-when-the-gateway-agrees]" in out, out


def test_no_client_is_a_declared_skip(tmp_path: Path) -> None:
    out = _run(tmp_path / "no-such-claude")

    assert "WARN  no `claude` binary — answered-by leg skipped" in out, out
    assert "UNVERIFIED" in out
    assert "TOTALS pass=0 fail=0 warn=1" in out, out
