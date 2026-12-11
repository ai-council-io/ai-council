"""Every key the repository mapper returns is declared by the schema that fronts it.

This hop has eaten five fields on this gateway already — `deleted_at`, `deleted`,
`branches`, `has_more`, `company_id` — and every one of them was invisible: pydantic
drops an undeclared key with no error, no warning and no failing test.

Migration 063 sends three more across it (`poll_consecutive_failures`, `poll_next_at`,
`poll_last_error`), and they are the only surface that says WHY a repository stopped
being polled. Dropped here, the operator gets a repository that quietly stops producing
analyses and nothing anywhere explaining it — which is the exact state the backoff was
built to end, reproduced one layer further out.

Derived from the PRODUCER rather than from a list written here: a test that enumerates
the keys is written by the same person who forgot one, so it forgets the same key.
"""

from __future__ import annotations

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import Repository as ProtoRepository
from api_gateway.routes.projects import _repository_to_response
from api_gateway.schemas.projects import RepositoryResponse


def _proto() -> ProtoRepository:
    """A repository as state-service fills it, with every field NON-EMPTY.

    Falsy values are what hide a mapper bug: `r.poll_last_error or None` maps an
    empty string to the same output as a missing field, so a proto full of defaults
    would let a mapper that reads the WRONG attribute pass.
    """
    return ProtoRepository(
        id="r-1",
        project_id="p-1",
        name="big-crm",
        description="the one that 404s",
        provider="gitlab",
        canonical_url="https://gl.example.com/wordpress/big-crm.git",
        provider_repo_id="207",
        default_branch="main",
        local_path="/projects/big-crm",
        last_polled_sha="abc",
        last_batch_sha="def",
        current_branch="main",
        poll_consecutive_failures=4,
        poll_next_at=Timestamp(seconds=1_790_000_000),
        poll_last_error="forge HTTP 404",
        created_at=Timestamp(seconds=1_780_000_000),
        updated_at=Timestamp(seconds=1_780_000_000),
    )


class TestTheSchemaDeclaresWhatTheMapperProduces:
    def test_no_key_is_dropped(self) -> None:
        produced = set(_repository_to_response(_proto()))
        declared = set(RepositoryResponse.model_fields)

        assert not produced - declared, (
            f"RepositoryResponse drops {sorted(produced - declared)} — pydantic removes "
            f"an undeclared key silently, so the field simply never reaches the browser"
        )

    def test_the_backoff_survives_with_its_values(self) -> None:
        """Declaring the keys is half of it; the mapper must also read the right
        attributes. Asserted through the model, because that is the object the route
        actually returns."""
        out = RepositoryResponse(**_repository_to_response(_proto()))

        assert out.poll_consecutive_failures == 4
        assert out.poll_last_error == "forge HTTP 404"
        assert out.poll_next_at is not None
        assert out.poll_next_at.startswith("2026-")

    def test_a_healthy_repository_reports_absence_not_a_date(self) -> None:
        """The other direction. `poll_next_at` absent means DUE NOW, and rendering an
        epoch-zero timestamp there would tell an operator the repository is blocked
        until 1970 — a warning where there is no problem."""
        healthy = _proto()
        healthy.poll_consecutive_failures = 0
        healthy.poll_next_at = Timestamp(seconds=0)
        healthy.poll_last_error = ""

        out = RepositoryResponse(**_repository_to_response(healthy))

        assert out.poll_next_at is None
        assert out.poll_last_error is None
        assert out.poll_consecutive_failures == 0
