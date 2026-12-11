"""The contract of ``ReadClaudeModelsWorkflow`` — the host CLI's model names.

Placed in ``ai_council_shared.workflows`` for the same reason as every other
cross-service Temporal contract: the orchestrator declares and runs the workflow,
review-service starts it BY NAME and decodes its result, and neither service may
import the other. A structurally-equal copy on each side would be two dataclasses
obliged to agree, and Temporal decodes by FIELD NAME — the day they diverge the
workflow fails to ACTIVATE and retries forever, which reads as "still loading".

``reason`` is how a failure travels: the workflow answers with this object even
when the host worker is absent or the settings file cannot be read. An empty
``models`` list is a valid answer ("the CLI names no model"), and ``reason`` is
what a reader shows when it is not.
"""

from __future__ import annotations

from dataclasses import dataclass, field

#: Bumped only if a field's MEANING changes. Decoding is by name, so adding an
#: optional field does not need one.
CATALOG_SCHEMA = "ai-council.claude-models/1"


@dataclass
class ClaudeModelOption:
    """One model the host's ``claude`` CLI is configured to run."""

    id: str
    label: str


@dataclass
class ClaudeModels:
    """What the host worker could name, and why it named nothing when it could not.

    ``source`` is the path of the settings file that was read — a path, never a
    value from its ``env`` block: the block carries the gateway credential, and this
    object crosses a service boundary (and Temporal's history).
    """

    models: list[ClaudeModelOption] = field(default_factory=list)
    source: str = ""
    reason: str = ""
    schema: str = CATALOG_SCHEMA


__all__ = ["CATALOG_SCHEMA", "ClaudeModelOption", "ClaudeModels"]
