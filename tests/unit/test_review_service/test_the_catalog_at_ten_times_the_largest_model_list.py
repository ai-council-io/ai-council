"""The model catalogue at ten times the largest host CLI configuration measured.

Unlike every other dispatching module in this service, this one's payload is bounded by the HOST's
``~/.claude/settings.json`` — five model keys at most on the measured install — not by the project.
The ten-times test is therefore about a larger configuration than any seen: the catalogue must still
travel as one tiny Temporal message and offer every model in order, so a future host that names many
gateway models cannot turn the settings page into a size wall (``tests.scale_profile``).
"""

from __future__ import annotations

import pytest
from ai_council_shared.workflows.claude_models import ClaudeModelOption, ClaudeModels
from review_service.domain.review_settings import ReviewerOffer
from review_service.host_models import TemporalModelCatalog

from tests.scale_profile import CLAUDE_MODEL_KEYS, HEADROOM


@pytest.mark.asyncio
async def test_the_catalogue_carries_ten_times_the_largest_measured_model_list() -> None:
    count = CLAUDE_MODEL_KEYS * HEADROOM
    models = [
        ClaudeModelOption(id=f"gateway-model-{number:03d}", label=f"Gateway model {number}")
        for number in range(count)
    ]

    async def read() -> ClaudeModels:
        return ClaudeModels(models=models, source="/home/operator/.claude/settings.json")

    catalog = TemporalModelCatalog(
        host="temporal:7233", namespace="ai-council", task_queue="ai-council-orchestrator",
        fallback=ReviewerOffer.built_in(), read=read,
    )
    applied: list[ReviewerOffer] = []

    assert await catalog.refresh_and_apply(applied.append) is True

    assert len(applied[0].models) == count
    assert applied[0].default == "gateway-model-000"
    assert applied[0].models[-1].id == f"gateway-model-{count - 1:03d}"
