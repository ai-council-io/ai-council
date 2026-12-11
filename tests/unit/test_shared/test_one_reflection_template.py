"""The reflection template exists once, and the check derives that rather than restating it.

They used to exist twice: `mcp_server/prompts/defaults.yml` and
`api_gateway/prompts/reflection_defaults.yml`, the second described in its own comment as
"mirrored from mcp-server defaults". It was not a mirror — three of the four templates had
drifted, and the drift was confined to the material added LATEST, which is the signature of a
copy that stopped being updated rather than of two intentions.

The damage was not a stale file. The api-gateway copy is a LIVE SURFACE: served by
`GET /api/v1/prompt-templates` and rendered on the UI's templates page, so an operator reading
it reasonably believed they were looking at the checkpoint agents receive. They were not — the
Stop hook renders the other one.

Syncing two files would have been a patch; they drifted silently once and would again. One copy
in `ai_council_shared/resources/` makes divergence impossible, and this gate is what keeps a
third copy from being added by someone who never reads this comment (AF-351, ADR-049).

The templates page was removed on 2026-11-17 together with the three templates nobody received;
one template — the completion checklist — and one renderer (mcp-server) remain.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import yaml
from ai_council_shared._resources import resource_path

REPO = Path(__file__).resolve().parents[3]

#: The name IS the contract between the renderer and its callers, so any YAML that defines it is
#: a copy of this template whatever it is called and wherever it sits.
#:
#: As a TOP-LEVEL KEY, not a text match: `mcp_tool_profiles.yml` mentions
#: `think_about_whether_you_are_done` because it is also a TOOL name, and a grep counted the
#: profile registry as a second copy of the template.
TEMPLATE_NAMES = frozenset({"think_about_whether_you_are_done"})


def _files_defining_the_templates() -> list[Path]:
    """Every YAML in the tree that DEFINES the template, found by search, not by a list.

    A list of known copies is the registry this project refuses: it has to be updated by
    whoever adds copy number three, which is exactly the person who will not.
    """
    done = subprocess.run(  # noqa: S603
        ["git", "grep", "-l", "think_about_whether_you_are_done",  # noqa: S607
         "--", "*.yml", "*.yaml"],
        cwd=REPO, capture_output=True, text=True, check=False,
    )
    candidates = {REPO / line for line in done.stdout.split() if line}
    # The move is not committed yet, so the new home may be untracked — union it in rather
    # than let an uncommitted state hide either copy.
    candidates |= set((REPO / "packages/shared/src/ai_council_shared/resources").glob("*.yml"))

    defining = []
    for path in sorted(candidates):
        if not path.exists():
            continue
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(loaded, dict) and set(loaded) >= TEMPLATE_NAMES:
            defining.append(path)
    return defining


def test_the_reflection_templates_are_defined_in_exactly_one_file() -> None:
    found = _files_defining_the_templates()

    assert len(found) == 1, (
        "the reflection templates are defined in more than one file — they drifted silently "
        f"once and one of the copies is served to the UI: {[str(p.relative_to(REPO)) for p in found]}"
    )


def test_that_one_file_is_the_shared_resource() -> None:
    """Which copy survives is the whole point: a service-local file is invisible to the other
    service, so 'one copy' inside `services/` would just be the same defect one rename away."""
    found = _files_defining_the_templates()

    assert found == [resource_path("reflection_prompt_defaults.yml")], (
        f"the surviving copy is not the shared resource both services load: {found}"
    )

