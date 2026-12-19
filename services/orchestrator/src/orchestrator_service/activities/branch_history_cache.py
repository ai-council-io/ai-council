"""The branch sweep's inference cache on graph-service."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import GetBranchInferenceRequest, RecordBranchInferenceRequest
from ai_council_shared.branch_inference import InferenceConditions, RecordedInference

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

    from ai_council_proto.ai_council.graph.v1 import BranchInferenceRecord, GraphServiceStub

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BranchHistoryCache:
    stub: GraphServiceStub
    project_id: str
    repo_id: str
    waiting_on: Callable[[str], AbstractAsyncContextManager[None]]

    async def read(self) -> tuple[dict[str, RecordedInference], InferenceConditions | None]:
        try:
            response = await self.stub.get_branch_inference(
                GetBranchInferenceRequest(project_id=self.project_id, repo_id=self.repo_id),
            )
            recorded = {
                rec.name: RecordedInference(
                    name=rec.name, branch_tip=rec.branch_tip, parent=rec.parent, hops=rec.hops,
                    answered_at=rec.answered_at, tip_since=rec.tip_since,
                )
                for rec in response.records
            }
            previous = InferenceConditions(
                default_branch=response.default_branch, shallow=response.shallow,
                recipe=response.recipe, landed=response.landed,
            ) if response.recorded else None
        except Exception:  # noqa: BLE001 — rank from Git if the cache cannot be read
            logger.warning("could not read branch inference for %s", self.repo_id, exc_info=True)
            return {}, None
        return recorded, previous

    async def write(self, records: list[BranchInferenceRecord], conditions: InferenceConditions) -> None:
        if not records and not conditions.landed:
            return
        try:
            async with self.waiting_on(f"{self.repo_id}: writing {len(records)} inference answer(s)"):
                await self.stub.record_branch_inference(RecordBranchInferenceRequest(
                    project_id=self.project_id, repo_id=self.repo_id, records=records,
                    finished=conditions.landed, default_branch=conditions.default_branch,
                    shallow=conditions.shallow, recipe=conditions.recipe,
                ))
        except Exception:  # noqa: BLE001 — losing a batch costs reuse, not a graph write
            logger.warning("could not write branch inference for %s", self.repo_id, exc_info=True)
