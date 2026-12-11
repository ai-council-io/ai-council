"""How THIS project is checked — the one place that name lives on the server side.

## What this is for

The completion checklist may name a command only if somebody recorded it FOR THIS PROJECT. The
alternatives were all guesses wearing an instruction's clothes:

* the detected stack knows keycloak uses Maven, which is not the same as knowing that
  `./mvnw test` is how its tests are run here (`get_technology_stack` on keycloak lists Maven,
  Make, Vite, Jest, Playwright, Vitest and Quarkus — a table from that to a command would pick
  one of them and be wrong);
* a language → command table is a hand-maintained registry, forbidden by
  `Correctness must not depend on a hand-maintained registry`;
* the deployment recipe answers a different question — how the project is STARTED.

So the source is a recorded setting, exactly as the deployment recipe is: written by a person on
the project's Deployment settings page or by an agent through `record_check_commands`, and
carrying what established it. Nothing is derived from the code.

There are TWO such settings, and this module is the one place that orders them: the free-form
record first, then the lint and test commands the project's Quality commands page has held since
ADR-035. Both were typed by somebody for this project; the second is older and narrower, so it
is the fallback rather than a separate answer.

## What it does NOT do

It does not judge a recorded command — anybody with the project's settings can write anything
there, and the evidence line is the only thing separating a command somebody RAN from one they
read off a build file. It does not notice a command that has gone stale: the checks of a project
whose build moved keep being printed until someone records the new ones.

Related: `mcp_server.tools.deployment` (the recipe this follows), ADR-206 (the checkpoint's road).
"""

from __future__ import annotations

from typing import Any

#: The settings keys. One spelling per side of the wire: the UI writes these same two names in
#: `ui/src/features/projects/settings/api/use-deployment.ts`, which no Python test can reach.
COMMANDS_KEY = "check_commands"
EVIDENCE_KEY = "check_commands_evidence"

#: The older screen that asks the same question — project settings → Quality commands, since
#: ADR-035: the lint and test commands a workspace task's pre-commit gate runs, typed by a
#: person for this project. Read as the fallback rather than left alone, because two settings
#: answering "how is this project checked" drift apart and nothing says which is in force.
_PRECOMMIT_KEY = "precommit"
_PRECOMMIT_LINES = (
    ("lint_command", "the project's linter is clean — `{}`"),
    ("test_command", "the project's tests pass — `{}`"),
)
_PRECOMMIT_EVIDENCE = (
    "recorded on this project's Quality commands settings page as its pre-commit commands"
)


def recorded_checks(settings: dict[str, Any] | None) -> tuple[list[str], str]:
    """Return the project's recorded checks and what established them.

    ``([], "")`` means nobody has recorded any — on EITHER settings page — and the renderer
    says so rather than filling the gap with a command of its own.

    Both stored shapes are decoded: a list, which is what both writers send, and a newline-
    separated string, which is what a hand-written PATCH to the free-form settings blob leaves
    behind. A reader that understood only its own writer's spelling would read such a project as
    having recorded nothing.
    """
    blob = settings or {}
    raw = blob.get(COMMANDS_KEY)
    if isinstance(raw, str):
        lines = raw.splitlines()
    elif isinstance(raw, list):
        lines = [str(item) for item in raw]
    else:
        lines = []
    commands = [line.strip() for line in lines if line.strip()]
    if commands:
        return commands, str(blob.get(EVIDENCE_KEY) or "").strip()

    # Nothing recorded here — fall back to the Quality commands the project already has. They
    # win nothing when both are set: the free-form record is the more specific statement, and
    # printing both would leave the reader with two lists and no way to tell which is in force.
    precommit = blob.get(_PRECOMMIT_KEY)
    if not isinstance(precommit, dict):
        return [], ""
    derived = [
        shape.format(command)
        for key, shape in _PRECOMMIT_LINES
        if (command := str(precommit.get(key) or "").strip())
    ]
    return derived, _PRECOMMIT_EVIDENCE if derived else ""
