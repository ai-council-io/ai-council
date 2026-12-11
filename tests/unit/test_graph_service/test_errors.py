"""A Neo4j failure keeps its cause on the way out of graph-service.

Before this mapping every RPC that touched Cypher failed the same way:
grpclib's fallback, ``UNKNOWN: Internal Server Error``. Two consequences, both
seen live on 2026-07-27:

* the analysis worker and the orchestrator could not tell a deadlock (replay it)
  from a transaction that exceeded the memory pool (replaying the same size
  cannot work), because both arrived as ``UNKNOWN``;
* the failed job recorded "Internal Server Error", naming no cause and no knob.

``code`` is a read-only property on the driver's exceptions, so these tests
build them the way the driver itself does when it decodes a wire failure —
``Neo4jError._hydrate_neo4j`` — rather than faking the type.
"""

from __future__ import annotations

import pytest
from graph_service.errors import MEMORY_POOL_CODE, neo4j_to_grpc
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from neo4j.exceptions import ConfigurationError, Neo4jError, ServiceUnavailable, SessionExpired

DEADLOCK_CODE = "Neo.TransientError.Transaction.DeadlockDetected"


def _wire_error(code: str, message: str = "boom") -> Neo4jError:
    return Neo4jError._hydrate_neo4j(code=code, message=message)  # noqa: SLF001 — the driver's own decoder; ``code`` has no setter


class TestTransientFailuresAreDistinguished:
    def test_deadlock_is_unavailable(self) -> None:
        """Retryable as-is: the same statement can win the lock next time."""
        mapped = neo4j_to_grpc(_wire_error(DEADLOCK_CODE, "ForsetiClient[0] can not acquire"))
        assert mapped is not None
        assert mapped.status is GRPCStatus.UNAVAILABLE

    def test_memory_pool_is_resource_exhausted_not_unavailable(self) -> None:
        """The distinction that matters: a replay at the same size is refused
        again. RESOURCE_EXHAUSTED tells the caller to shrink the work rather
        than to try harder."""
        mapped = neo4j_to_grpc(
            _wire_error(MEMORY_POOL_CODE, "would use more than the limit 537.6 MiB"),
        )
        assert mapped is not None
        assert mapped.status is GRPCStatus.RESOURCE_EXHAUSTED

    def test_memory_pool_message_names_the_knob(self) -> None:
        mapped = neo4j_to_grpc(_wire_error(MEMORY_POOL_CODE))
        assert mapped is not None
        assert "dbms.memory.transaction.total.max" in (mapped.message or "")
        assert "NEO4J_TX_MEMORY_MAX" in (mapped.message or "")


class TestCauseSurvives:
    @pytest.mark.parametrize(
        "code",
        [DEADLOCK_CODE, MEMORY_POOL_CODE, "Neo.ClientError.Schema.ConstraintValidationFailed"],
    )
    def test_the_neo4j_code_is_in_the_message(self, code: str) -> None:
        """Whatever else changes, the operator must be able to search for this."""
        mapped = neo4j_to_grpc(_wire_error(code, "detail"))
        assert mapped is not None
        assert code in (mapped.message or "")
        assert "detail" in (mapped.message or "")

    def test_never_a_bare_internal_server_error(self) -> None:
        mapped = neo4j_to_grpc(_wire_error(DEADLOCK_CODE))
        assert mapped is not None
        assert (mapped.message or "") != "Internal Server Error"


class TestDriverLevelFailures:
    @pytest.mark.parametrize("exc", [ServiceUnavailable("down"), SessionExpired("gone")])
    def test_connectivity_failures_are_unavailable(self, exc: Exception) -> None:
        mapped = neo4j_to_grpc(exc)
        assert mapped is not None
        assert mapped.status is GRPCStatus.UNAVAILABLE

    def test_deterministic_failures_are_internal(self) -> None:
        """A syntax error or a bad config will fail identically forever —
        marking it retryable would spend three attempts proving that."""
        mapped = neo4j_to_grpc(_wire_error("Neo.ClientError.Statement.SyntaxError"))
        assert mapped is not None
        assert mapped.status is GRPCStatus.INTERNAL

    def test_driver_configuration_error_is_internal(self) -> None:
        mapped = neo4j_to_grpc(ConfigurationError("bad uri"))
        assert mapped is not None
        assert mapped.status is GRPCStatus.INTERNAL


class TestNonNeo4jExceptionsAreLeftAlone:
    def test_unrelated_exception_is_not_mapped(self) -> None:
        assert neo4j_to_grpc(ValueError("not a database problem")) is None

    def test_a_deliberate_grpc_error_passes_through(self) -> None:
        """Handlers raise INVALID_ARGUMENT on their own (diagram validation, for
        one). Re-mapping those would turn a caller's mistake into a server fault."""
        assert neo4j_to_grpc(GRPCError(GRPCStatus.INVALID_ARGUMENT, "bad mermaid")) is None
