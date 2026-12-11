"""Every field of the state-service ``AnalysisJob`` crosses the gateway, or is classified.

Two readers show a job: the analysis page (``GET /analysis/{job_id}`` →
``AnalysisProgressResponse``) and the history lists (``GET /projects/{id}/jobs`` →
``JobSummary``). A ``response_model`` is a filter, so a field the proto carries and the schema
does not name is dropped with no error anywhere — the class this gateway has lost five fields to
(see ``test_every_project_field_is_declared_or_classified.py``). ``notices`` (migration 073) is the
field that prompted this gate: without it here, a run's "184 of 1 949 entries refreshed" would
have left state-service and reached nobody.

The population is the PROTO (``dataclasses.fields(AnalysisJob)``), never a list of expected keys:
a field added next year is in this gate without anybody remembering this file.

What this gate cannot see: that a declared field carries the right VALUE — the route tests do.
"""

from __future__ import annotations

import dataclasses

import pytest
from ai_council_proto.ai_council.state.v1 import AnalysisJob
from api_gateway.schemas.analysis import AnalysisProgressResponse
from api_gateway.schemas.jobs import JobSummary
from pydantic import BaseModel

#: Proto field -> the schema field it arrives as, per schema.
RENAMED: dict[type[BaseModel], dict[str, str]] = {
    AnalysisProgressResponse: {
        "id": "job_id",
        "progress": "progress_percent",
        "repo_heads_json": "repo_heads",
        "commits_json": "commits",
    },
    JobSummary: {"commits_json": "commits"},
}

#: Proto field -> why that schema deliberately does not send it.
WITHHELD: dict[type[BaseModel], dict[str, str]] = {
    AnalysisProgressResponse: {
        "project_id": "the route is addressed by job id; the page already knows its project",
        # started_at / finished_at were withheld here as "the progress page shows progress, not
        # timing" until 2026-09-30: the page now says how long a run has been going, because a
        # stage that runs half an hour looked the same at its first minute and its last.
    },
    JobSummary: {
        "repo_heads_json": "a per-repository snapshot for the single-job view, not for a list row",
    },
}

_MIN_PROTO_FIELDS = 9


def _proto_fields() -> list[str]:
    names = [f.name for f in dataclasses.fields(AnalysisJob)]
    assert len(names) >= _MIN_PROTO_FIELDS, f"the walk found only {names}"
    return names


@pytest.mark.parametrize("schema", [AnalysisProgressResponse, JobSummary], ids=lambda s: s.__name__)
@pytest.mark.parametrize("field", _proto_fields())
def test_every_proto_field_crosses_or_is_classified(schema: type[BaseModel], field: str) -> None:
    declared = set(schema.model_fields)
    if field in WITHHELD[schema]:
        assert len(WITHHELD[schema][field].split()) >= 5, "a withheld field needs a reason"
        return
    target = RENAMED[schema].get(field, field)
    assert target in declared, (
        f"AnalysisJob.{field} does not reach {schema.__name__}: declare it, or classify it "
        "here with the reason it must not cross"
    )


def test_notices_cross_both_readers() -> None:
    """The control that makes the gate a finding: the field it was written for."""
    assert "notices" in AnalysisProgressResponse.model_fields
    assert "notices" in JobSummary.model_fields
