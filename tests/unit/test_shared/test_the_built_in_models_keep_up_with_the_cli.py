"""The built-in Claude list keeps up with the CLI that runs it.

`BUILT_IN_CLAUDE_MODELS` is what an installation offers when its CLI settings name no
model, and its FIRST entry is the default of the AI chat, the code reviewer and the ticket
distiller. It is written by hand, and it went stale without a sound: from 2026-10-20 the
chat of every project that had not chosen ran ``claude-sonnet-5`` while the CLI's own
``sonnet`` was ``claude-sonnet-5-5`` (knowledge/note/5a718b52a6de4179a7d39a90d0482663).

The truth the list must agree with is the CLI itself. Asked for a family alias
(``sonnet``), the CLI resolves it to that family's latest full id and names it in its
``init`` event BEFORE any request leaves the machine — measured on 2.1.311 against an
unreachable gateway, with a full id echoed verbatim as the control. So this gate asks the
installed ``claude``, offline, what each family in the list resolves to, and holds the
list to two rules:

* every family's latest id is offered, and first among that family's ids;
* the list's first entry is the latest Sonnet — the default is Sonnet (ADR-165, the
  owner's decision of 2026-09-24).

Families are read off the list's own ids, so a family added to the list joins the gate.

**Blind spots — read before trusting a green run.**

* A family the list never mentions is not asked about.
* The CLI asked is the one on THIS machine's PATH, not the ``stable`` one a customer's
  host-runtime installs; with no ``claude`` here the gate is skipped and says so.
* An id the API has retired still passes: the CLI does not know the API's catalogue.
"""

from __future__ import annotations

import json
import os
import re
import select
import shutil
import signal
import subprocess
from pathlib import Path

import pytest
from ai_council_shared.host_claude import BUILT_IN_CLAUDE_MODELS

#: The family whose latest model is the default of every reader of the list.
_DEFAULT_FAMILY = "sonnet"

#: Loopback port 9 (discard) refuses the connection: nothing the probe starts can leave
#: this machine, and the process is stopped after its first line in any case.
_UNREACHABLE_GATEWAY = "http://127.0.0.1:9"

#: The CLI writes ``init`` within half a second (measured 0.38-0.43 s); the margin is for
#: a loaded machine, not for a slow answer.
_PROBE_SECONDS = 30.0

#: A full id no family alias can produce. The CLI must hand it back verbatim — the
#: control that the probe reads the CLI's resolution and not, say, a default of its own.
_CONTROL_ID = "claude-probe-control-0"

_FAMILY = re.compile(r"claude-([a-z]+)-.+")

_OFFERED = [model_id for model_id, _label in BUILT_IN_CLAUDE_MODELS]


def _family(model_id: str) -> str:
    match = _FAMILY.fullmatch(model_id)
    assert match, (
        f"{model_id!r} in BUILT_IN_CLAUDE_MODELS is not a full Claude id "
        "(claude-<family>-<version>); the gate cannot ask the CLI about it"
    )
    return match.group(1)


_FAMILIES = tuple(dict.fromkeys(_family(model_id) for model_id in _OFFERED))


def _cli() -> str:
    found = shutil.which("claude")
    if found is None:
        pytest.skip("no `claude` CLI on PATH — nothing to hold the built-in list against")
    return found


def _first_line(proc: subprocess.Popen[bytes]) -> bytes:
    assert proc.stdout is not None
    ready, _, _ = select.select([proc.stdout], [], [], _PROBE_SECONDS)
    assert ready, f"the CLI wrote nothing in {_PROBE_SECONDS:.0f} s — the instrument is broken"
    return proc.stdout.readline()


def _runs(cli: str, model: str, home: Path) -> str:
    """The model the CLI says it will run for ``--model <model>``, off its ``init`` event.

    The environment is built from nothing: the operator's ``ANTHROPIC_DEFAULT_*`` would
    remap an alias, and their settings, hooks and credentials are none of this probe's
    business (``--setting-sources ""``, a private ``HOME`` and config directory).
    """
    environment = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", ""),
        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
        "ANTHROPIC_API_KEY": "probe-not-a-key",
        "ANTHROPIC_BASE_URL": _UNREACHABLE_GATEWAY,
    }
    proc = subprocess.Popen(
        [cli, "-p", "--setting-sources", "", "--model", model,
         "--output-format", "stream-json", "--verbose", "probe"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env=environment, cwd=home, start_new_session=True,
    )
    try:
        line = _first_line(proc)
    finally:
        # The CLI keeps retrying the unreachable gateway; stop it and everything it
        # started, not just its pid.
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
    event = json.loads(line)
    assert event.get("type") == "system" and event.get("subtype") == "init", (
        f"the CLI's first event is not `init` — the instrument is broken: {line[:200]!r}"
    )
    named = event.get("model")
    assert isinstance(named, str) and named, f"`init` names no model: {line[:200]!r}"
    return named


@pytest.fixture(scope="module")
def resolved(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """What the CLI runs for each family alias in the list, and for the control id."""
    cli = _cli()
    home = tmp_path_factory.mktemp("cli-home")
    return {name: _runs(cli, name, home) for name in (*_FAMILIES, _CONTROL_ID)}


def test_the_instrument_reads_the_cli_s_own_resolution(resolved: dict[str, str]) -> None:
    assert resolved[_CONTROL_ID] == _CONTROL_ID, (
        f"a full id came back as {resolved[_CONTROL_ID]!r} — the probe does not read "
        "what the CLI resolves, so nothing below measures the list"
    )
    for family in _FAMILIES:
        assert _family(resolved[family]) == family, (
            f"`{family}` resolved to {resolved[family]!r}, not a {family} id — "
            "the instrument is broken, or the CLI no longer knows the alias"
        )


@pytest.mark.parametrize("family", _FAMILIES)
def test_each_family_s_latest_model_is_offered_first_in_its_family(
    family: str, resolved: dict[str, str],
) -> None:
    latest = resolved[family]
    assert latest in _OFFERED, (
        f"the CLI runs {latest!r} for `{family}`, and BUILT_IN_CLAUDE_MODELS does not "
        f"offer it — add it in ai_council_shared/host_claude.py before the older "
        f"{family} ids"
    )
    first_of_family = next(model_id for model_id in _OFFERED if _family(model_id) == family)
    assert first_of_family == latest, (
        f"{first_of_family!r} is offered before {latest!r}, the {family} the CLI runs "
        "today — the latest of a family comes first"
    )


def test_the_default_is_the_latest_sonnet(resolved: dict[str, str]) -> None:
    assert _OFFERED[0] == resolved[_DEFAULT_FAMILY], (
        f"the default (the list's first entry) is {_OFFERED[0]!r}, while the CLI's "
        f"`{_DEFAULT_FAMILY}` is {resolved[_DEFAULT_FAMILY]!r} — every project that chose "
        "no model would run an older one"
    )
