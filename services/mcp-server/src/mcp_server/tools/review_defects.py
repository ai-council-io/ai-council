"""Each finding of a review checked against the open defects of the reader's line (ADR-234, DF-7.6).

A finding the register already holds names that defect, so the agent updates it rather than filing a duplicate; a
finding the register does not hold is offered as a `create_defect` call carrying the register's tags. The check
writes nothing: filing, updating and deciding whether a finding is a product defect at all stay with the agent.

The search is `defects_tool.near_open_defects` — the one `create_defect` asks before filing — over the open and
in-progress defects of the caller's line, read once per review.

What it does NOT see: a defect described in other words (the search ranks by wording, like `create_defect`'s), and a
defect bound to the same file with different wording — the knowledge listing carries no `affected_patterns`, and the
one road that reads knowledge by file path (`context-for-path`) records a delivery, which a review must not do. A
register that could not be read, or a check out of time, is said in words and never read as "no open defect".
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import httpx

from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.tools import defects_tool as dt
from mcp_server.tools.branch_anchors import read_line

logger = logging.getLogger(__name__)

#: How long the check may take after the review is collected. It runs inside the margin the poll keeps for its
#: answer (`agent_budgets.MCP_COLLECT_MARGIN_SECONDS`, 120 s) and must end well inside it, or the proxy cuts the call
#: and the review is lost with it — pinned by
#: `tests/unit/test_mcp_server/test_a_review_finding_is_checked_against_the_open_defects.py`.
REGISTER_CHECK_SECONDS: Final[float] = 30.0

#: Searches in flight at once; a review rarely raises more than a few dozen findings.
_SEARCHES_IN_FLIGHT: Final[int] = 4

#: The review's grade as the register's severity. Ungraded takes `major`, the register's default (ADR-234, DF-5.1a).
_SEVERITY: Final[Mapping[str, str]] = {
    "critical": "blocker", "high": "major", "medium": "major", "low": "minor", "info": "minor",
}


@dataclass(frozen=True)
class RegisterCheck:
    """What the register said about each finding, by its position in the review's list; ``unchecked`` names why it
    said nothing, and then no finding may be read as new."""

    near: Mapping[int, Sequence[Mapping[str, Any]]]
    proposals: Mapping[int, str]
    unchecked: str = ""

    def lines_for(self, index: int) -> list[str]:
        """The lines printed under finding ``index``."""
        if self.unchecked:
            return []
        if near := self.near.get(index):
            ids = ", ".join(f"{dt.short_id(str(row.get('fqn') or ''))} ({row.get('title') or ''})" for row in near)
            return [f"      register: may be open defect {ids} — if it is, update_defect it rather than file another"]
        return [f"      register: no open defect reads like this — if it is a product defect: {self.proposals[index]}"]

    def header(self) -> list[str]:
        """The line above the findings: what was checked, or why nothing was."""
        if self.unchecked:
            return [
                f"  defect register: NOT CHECKED — {self.unchecked}. Whether a finding is already an open defect is "
                "unknown: look with list_defects before filing one.",
            ]
        return ["  defect register: each finding checked against the open defects of your line; nothing was written."]


async def check_findings(
    client: AsyncHTTPClient, project_id: str, findings: Sequence[Mapping[str, Any]],
) -> RegisterCheck | None:
    """The register's word on each finding, or ``None`` when there is no finding to check."""
    if not findings:
        return None
    try:
        return await asyncio.wait_for(_check(client, project_id, findings), timeout=REGISTER_CHECK_SECONDS)
    except TimeoutError:
        return RegisterCheck({}, {}, unchecked=f"the check ran out of its {REGISTER_CHECK_SECONDS:g} s of time")
    except httpx.HTTPStatusError as exc:
        logger.warning("review: the defect register could not be read for %s", project_id, exc_info=True)
        return RegisterCheck({}, {}, unchecked=f"the gateway answered {exc.response.status_code}")
    except Exception as exc:
        # The review's own answer is worth more than this enrichment: whatever broke here is said beside the
        # findings, never allowed to take them down with it.
        logger.warning("review: the defect register check failed for %s", project_id, exc_info=True)
        return RegisterCheck({}, {}, unchecked=f"the check failed ({type(exc).__name__})")


async def _check(client: AsyncHTTPClient, project_id: str, findings: Sequence[Mapping[str, Any]]) -> RegisterCheck:
    active = await dt.active_defects(client, project_id)
    line = await read_line(client, project_id)
    gate = asyncio.Semaphore(_SEARCHES_IN_FLIGHT)

    async def near(finding: Mapping[str, Any]) -> list[dict[str, Any]]:
        async with gate:
            return await dt.near_open_defects(client, project_id, active, _query(finding), line=line)

    found = await asyncio.gather(*(near(f) for f in findings))
    near_by_index = {i: hits for i, hits in enumerate(found) if hits}
    fresh = [i for i in range(len(findings)) if i not in near_by_index]
    vocabulary = await dt._component_vocabulary(client, project_id) if fresh else {}
    proposals = {i: _proposal(findings[i], vocabulary) for i in fresh}
    return RegisterCheck(near_by_index, proposals)


def _query(finding: Mapping[str, Any]) -> str:
    """What a finding says, as the symptom `create_defect` would be asked about: its name, its judgement, its files."""
    parts = [str(finding.get(k) or "") for k in ("title", "judgement")]
    parts += _paths(finding)
    return "\n".join(p for p in parts if p)


def _paths(finding: Mapping[str, Any]) -> list[str]:
    return list(dict.fromkeys(str(p.get("file_path") or "") for p in finding.get("places") or [] if p.get("file_path")))


def _proposal(finding: Mapping[str, Any], vocabulary: dt.Vocabulary) -> str:
    """The `create_defect` call for this finding, filled with what the finding and the vocabulary say."""
    paths = _paths(finding)
    component = next((c for p in paths if (c := proposed_component(p, vocabulary))), "")
    name = str(finding.get("title") or finding.get("judgement") or "").strip()
    severity = _SEVERITY.get(str(finding.get("severity") or "").lower(), "major")
    # The review's answer is plain text, so the placeholders are bracketed, not angle-bracketed: no reader may take
    # them for markup.
    title = f"Defect: {name} — {component or '[component]'}"
    args = [
        f"title={json.dumps(title, ensure_ascii=False)}",
        f"component={json.dumps(component or '[architecture group, or the first directory of the path]')}",
        f"severity={json.dumps(severity)}",
        f"symptom={json.dumps(str(finding.get('judgement') or name), ensure_ascii=False)}",
    ]
    if paths:
        args.append(f"affected_patterns={json.dumps(paths, ensure_ascii=False)}")
    return f"create_defect({', '.join(args)}) — the title in your knowledge base's language"


def proposed_component(path: str, vocabulary: dt.Vocabulary) -> str:
    """The register's component for a repository path: the deepest directory that is an architecture group, else the
    path's first directory when the vocabulary holds it, else "" — never a guess the vocabulary does not support."""
    if not isinstance(vocabulary, Mapping) or not vocabulary.get("analysed"):
        return ""
    directories = [dt.component_slug(d) for d in path.strip("/").split("/")[:-1] if d]
    groups = set(vocabulary.get("groups") or ())
    for directory in reversed(directories):
        if directory in groups:
            return directory
    if directories and directories[0] in set(vocabulary.get("path_segments") or ()):
        return directories[0]
    return ""
