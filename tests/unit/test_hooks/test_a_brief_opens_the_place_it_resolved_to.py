"""A brief opens the KB-first gate for the place its target lives in, however the target was named.

The gate opens per place: a knowledge call whose ARGUMENTS name the territory (the transcript half),
or the marker `council-hooks kb-marker` writes. On keycloak, 2026-10-27
(`knowledge/note/8c78851ce7374f6e95e88c81f5ac2622`), the agent asked
`brief_me_on("DefaultBruteForceProtector")`; the base resolved it to a class in
`services/src/…/DefaultBruteForceProtector.java`, and the very next `Read` of that file was refused —
the class name carries no path, and the marker knew only that "the base was asked". The agent asked
again by path, about the same place.

The brief now names its target's file (`<brief … file="…">`, `test_a_brief_names_the_file_its_target_lives_in.py`),
and `council-hooks kb-marker` opens that file's territory. The answer is built by mcp-server's REAL `_fmt_brief`
and handed to the hook in the shape measured on a live payload (`knowledge_read.response_strings`):
a STRING holding `{"result": "<brief …>"}` — so a renamed attribute fails here, not in a session.

What this does NOT give: the transcript half still reads only arguments. The place the base resolved
a name to is known only from the answer, which only the PostToolUse hook sees; if its marker fails to
land, the gate refuses once — and its refusal now names the one call that opens the place.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from mcp_server.tools.enforcement import _fmt_brief

from tests.council_hooks_program import hook_command
from tests.unit.test_hooks.gate_stand import GateStand, read_of, refused


def _brief_text(target_file: str) -> str:
    return _fmt_brief({
        "target_fqn": "java_class/org.acme.api.Handler", "target_type": "Class",
        "target_file": target_file, "summary": "No saved knowledge for this entity.",
    })


def _asked_by_name(stand: GateStand, answer: str) -> None:
    """The brief by class name — in the transcript, and through `council-hooks kb-marker` with its answer."""
    call = {"type": "tool_use", "id": "toolu_brief", "name": "mcp__ai-council__brief_me_on",
            "input": {"target": "Handler"}}
    stand.write(stand.parent, {"type": "assistant", "message": {"role": "assistant", "content": [call]}})
    body = {
        "hook_event_name": "PostToolUse", "session_id": stand.session,
        "transcript_path": str(stand.parent), "cwd": str(stand.proj),
        "tool_name": "mcp__ai-council__brief_me_on", "tool_input": {"target": "Handler"},
        "tool_response": json.dumps({"result": answer}),
    }
    proc = subprocess.run(  # noqa: S603
        hook_command(stand.hooks, "kb-marker"),
        input=json.dumps(body), capture_output=True, text=True, check=False, timeout=60,
        cwd=str(stand.proj), env=stand.env(),
    )
    assert proc.returncode == 0, proc.stderr


@pytest.fixture
def stand(tmp_path: Path) -> GateStand:
    return GateStand(tmp_path)


@pytest.mark.parametrize("stored", [
    "services/api/x.py",               # a project that stores paths from its repository root
    "acme-api/services/api/x.py",      # one that stores the repository's name, not the checkout's
], ids=["repository-relative", "under-a-repository-root"])
def test_a_brief_by_name_opens_the_place_of_the_file_it_resolved_to(stand: GateStand, stored: str) -> None:
    _asked_by_name(stand, _brief_text(stored))

    assert not refused(stand.run("Read", read_of(stand.proj / "services/api/x.py"))), (
        "the base answered about services/api, and the gate still refused it"
    )


def test_a_brief_that_names_no_file_opens_no_place(stand: GateStand) -> None:
    """The control: the same call by name, with an answer naming no file (a package), leaves the
    place closed — what opened it above was the file in the answer, not the call."""
    _asked_by_name(stand, _brief_text(""))

    assert refused(stand.run("Read", read_of(stand.proj / "services/api/x.py")))


def test_a_brief_opens_only_the_place_it_named(stand: GateStand) -> None:
    """A brief about `services/api` does not open a neighbour."""
    (stand.proj / "services/billing").mkdir(parents=True)
    (stand.proj / "services/billing/y.py").write_text("y\n", encoding="utf-8")
    _asked_by_name(stand, _brief_text("services/api/x.py"))

    assert refused(stand.run("Read", read_of(stand.proj / "services/billing/y.py")))


def test_a_file_the_checkout_does_not_hold_opens_nothing(stand: GateStand) -> None:
    """A stored path the working tree does not have — another repository of the project, a file
    deleted locally — names no place here, and opens none."""
    _asked_by_name(stand, _brief_text("other-repo/lib/z.py"))

    assert refused(stand.run("Read", read_of(stand.proj / "services/api/x.py")))
