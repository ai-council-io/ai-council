"""Stack guidance handler — serves framework-specific expert knowledge.

Resolves the best matching curated guide for a project's detected technology stack, from the
static ``.md`` guides that ship with analysis-plugins.

## There is no model fallback, and there never effectively was one

A second phase used to ask an LLM through `ai_council_shared.llm_client` when no curated guide
matched. That path required an API key on the Council side, defaulted to `provider: none`, and
so returned an empty string on every installation — the fallback existed in the code and never
once in production. Council does not hold an LLM key by decision (ADR-055, ADR-071: model work
runs on the host agent substrate), so the phase was removed rather than repaired.

What replaced it is the honest answer: the detected stack, plus the fact that no curated guide
covers it yet. That is information — the reader learns the detection worked and the gap is in
the guide library — where an empty string was indistinguishable from a failed lookup.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_plugins.l0_stack.guides.loader import (
    get_guide,
    select_guide_for_stack,
)
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    ProjectRequest,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from rag_service.config import settings

logger = logging.getLogger(__name__)


class StackGuidanceHandler:
    """Resolves and returns expert guidance for a project's tech stack.

    Uses the same guide loader as the analysis pipeline but executes
    inside the rag-service where analysis-plugins is available.
    """

    async def get_guidance(
        self,
        project_id: str,
        focus: str = "",
    ) -> dict[str, Any]:
        """Get guidance for the project's technology stack.

        Returns:
            Dict with keys: guidance, guide_tech_name, source,
            technologies (list of tech dicts).
        """
        # Fetch detected technologies from Neo4j.
        techs = await self._fetch_technologies(project_id)

        if not techs:
            return {
                "guidance": _NO_STACK_DETECTED,
                "guide_tech_name": "",
                "source": "none",
                "technologies": [],
            }

        # The curated expert guide.
        guide_result = None
        if focus:
            guide_content = get_guide(focus.lower().replace(" ", "_"))
            if guide_content:
                guide_result = (focus, guide_content)

        if guide_result is None:
            guide_result = select_guide_for_stack(techs)

        if guide_result is not None:
            tech_name, guide_content = guide_result
            return {
                "guidance": guide_content,
                "guide_tech_name": tech_name,
                "source": "static_guide",
                "technologies": techs,
            }

        return {
            "guidance": _no_guide_for_stack(techs),
            "guide_tech_name": "",
            "source": "none",
            "technologies": techs,
        }

    async def _fetch_technologies(
        self, project_id: str
    ) -> list[dict[str, str]]:
        """Fetch Technology nodes from Neo4j."""
        stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
        try:
            resp = await stub.get_technologies(
                ProjectRequest(project_id=project_id)
            )
            rows = json.loads(resp.json_payload or "{}").get("technologies", [])
            result: list[dict[str, str]] = []
            for row in rows:
                vals = {k: str(v or "") for k, v in row.items()}
                result.append({
                    "name": vals.get("name", ""),
                    "display_name": vals.get("display_name", ""),
                    "category": vals.get("category", ""),
                    "version": vals.get("version", "") or "",
                    "confidence": vals.get("confidence", "0"),
                })
            return result
        except Exception:
            logger.exception("Failed to fetch technologies for project %s", project_id)
            return []
        finally:
            await close_channel_safely(channel)


#: What a project with no detected technologies gets. An empty string here read as "no guidance
#: exists"; the truth is that the stack detector found nothing to match a guide against, and
#: that points at the analysis rather than at the guide library.
_NO_STACK_DETECTED = (
    "No technologies were detected for this project, so no stack guide can be matched. "
    "That is a fact about the analysis, not about the guide library: run an analysis "
    "(layer L0_stack detects the stack) and ask again."
)


def _no_guide_for_stack(techs: list[dict[str, str]]) -> str:
    """The answer when the stack is known and no curated guide covers it.

    Names the stack it looked for. An empty string was indistinguishable from a failed lookup,
    and it also hid the useful half: the detection worked, and the gap is a guide nobody has
    written yet.
    """
    named = ", ".join(
        f"{t['display_name'] or t['name']} {t['version']}".strip()
        if t.get("version")
        else (t["display_name"] or t["name"])
        for t in techs
        if t.get("display_name") or t.get("name")
    )
    return (
        f"No curated guide covers this stack yet. Detected: {named or '(unnamed)'}.\n\n"
        "The stack itself is above — use it, plus `list_conventions` for this project's own "
        "rules and `brief_me_on` for the module you are about to touch."
    )
