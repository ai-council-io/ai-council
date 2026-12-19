"""The terminal page distinguishes an empty installation from an interrupted read."""
from collections.abc import AsyncIterator

import pytest
from ai_council_proto.ai_council.state.v1 import ListForgeDestinationsResponse as Page
from forge_service.config import Settings
from forge_service.forge_build import ForgeBuild
from forge_service.forge_preflight import diagnose
from forge_service.provider_table import OPEN_TABLE


@pytest.mark.parametrize(("numbers", "complete"), [([], False), ([1], True), ([1, 3], False), ([2], False)])
async def test_pages(numbers: list[int], complete: bool) -> None:
    async def pages() -> AsyncIterator[Page]:
        for n in numbers:
            yield Page(sequence=n, last=n == numbers[-1])

    report = await diagnose(ForgeBuild(Settings(), OPEN_TABLE), pages())
    assert report.complete is complete
    assert report.issues == ([] if complete else ["inventory_incomplete"])
    assert report.checked_at
    assert not report.checks
