"""`project_message` treats a nested message the way it treats the top level.

The gateway's projection derives fields from the message so a new contract field reaches the
client untouched. One level down that guarantee used to stop: a repeated message came back as the
raw betterproto object, and FastAPI's encoder then rendered its `Timestamp` as
`{"seconds": …, "nanos": …}` — an instant at the epoch where the top level says `null` for
"never". Measured on the two run messages the document and ticket routes project.
"""

from __future__ import annotations

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import DocumentIngestRun, ListDocumentIngestRunsResponse
from api_gateway.message_projection import project_message


def test_a_timestamp_inside_a_repeated_message_is_seconds_or_null() -> None:
    response = ListDocumentIngestRunsResponse(
        runs=[
            DocumentIngestRun(started_at=Timestamp(seconds=1_700_000_000), finished_at=Timestamp()),
        ],
    )

    projected = project_message(response)

    [run] = projected["runs"]  # type: ignore[misc]
    assert isinstance(run, dict), "a nested message must come back projected, not as the raw object"
    assert run["started_at"] == 1_700_000_000
    assert run["finished_at"] is None, "an unset Timestamp is 'never', not the epoch"


def test_the_top_level_and_the_nested_level_agree() -> None:
    """Control: the same message projected on its own and inside a list gives the same dict."""
    run = DocumentIngestRun(started_at=Timestamp(seconds=42))

    alone = project_message(run)
    nested = project_message(ListDocumentIngestRunsResponse(runs=[run]))["runs"][0]  # type: ignore[index]

    assert nested == alone
