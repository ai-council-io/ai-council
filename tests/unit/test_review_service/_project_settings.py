"""A project settings store for servicer tests (ADR-165).

Every road that starts a review reads the project's choice of reviewer first, so a
servicer built for a test that runs a review needs a store. `NoChoice` is a project
that chose nothing — reviewed by the defaults — which is what every test written before
the setting existed was, in effect, asking for.
"""

from __future__ import annotations

from collections.abc import Mapping

from review_service.domain.knowledge_review_settings import Measurements


class NothingMeasured:
    """How a project's knowledge reviewers measured, for a project where none was (R-KR-39)."""

    async def of(self, project_id: str) -> Measurements:
        return Measurements()


class NoChoice:
    """A project whose settings hold no ``review`` section."""

    async def read(self, project_id: str) -> Mapping[str, object]:
        return {}

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]:
        return {section: dict(value)}
