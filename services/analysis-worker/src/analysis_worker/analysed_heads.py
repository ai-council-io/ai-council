"""Which commit each scan unit's tree was at when this run read it — stamped on the L9 scores.

What it does not do: it names the COMMIT, not the content. A `local` project's live tree may
carry uncommitted edits, and two runs at the same commit over different working-tree states
read the same here. An external scanner reading the same tree has the same blind spot, so a
comparison of the two still compares like with like.

The health score compares this with the revision an external rating describes (a SonarQube
rating from a scan two months old sat beside a native analysis of the same morning on
2026-10-21, and nothing stored could say so). The answer comes from the tree this worker read,
through the one shared `git_branches.rev_parse` — the doer's own word, not what a trigger
believed it had asked for.

Units are keyed the way external scan units are: by repository directory under a multi-repo
root, and `""` for a legacy root that is itself the repository.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from ai_council_plugins.context import AnalysisResult
from ai_council_shared.git_branches.runner import rev_parse

from analysis_worker.repo_paths import repo_dir_names

logger = logging.getLogger(__name__)

#: The property every `QualityAssessment` carries: JSON `{unit: commit}`.
ANALYZED_HEADS_PROPERTY = "analyzed_heads"


async def analysed_heads(project_path: str) -> dict[str, str]:
    """`{unit: commit}` for every unit whose tree git can name; a unit it cannot is left out."""
    root = Path(project_path)
    names = repo_dir_names(root)
    units = {name: root / name for name in names} if names else {"": root}
    heads: dict[str, str] = {}
    for unit, tree in units.items():
        sha, reason = await rev_parse(tree, "HEAD")
        if sha:
            heads[unit] = sha
        else:
            logger.info("No commit for scan unit %r at %s: %s", unit, tree, reason)
    return heads


def stamp_analysed_heads(result: AnalysisResult, heads: dict[str, str]) -> None:
    """Put the heads on every `QualityAssessment` of an L9 result.

    No known head is written as `None`, not left out: the store merges properties, so an omitted
    key would keep the commit an earlier run wrote, and that commit would then vouch for scores
    computed on a tree nobody could name. `None` travels as an absence and removes it.
    """
    value = json.dumps(heads, sort_keys=True) if heads else None
    for node in result.nodes:
        if node.label == "QualityAssessment":
            node.properties[ANALYZED_HEADS_PROPERTY] = value
