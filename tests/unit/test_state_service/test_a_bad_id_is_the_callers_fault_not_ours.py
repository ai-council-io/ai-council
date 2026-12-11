"""A value no column can hold is the CALLER's to fix, and says so.

## What it used to do instead

`UNKNOWN: Internal Server Error`, with a traceback in our log. Measured on production
2026-09-17: a malformed UUID reaching `GetTask` produced that 2 344 times in one window for a
single id shape.

Two things follow from the wrong status, and the second is worse:

* **`UNKNOWN` is in the shared retry set.** A request that can never succeed was replayed —
  the same bad id, the same refusal, every attempt.
* **It blames us.** `UNKNOWN` plus a traceback reads as "the server is broken", so the caller
  retries rather than fixing what it sent, and an operator reading the log goes looking for a
  fault in state-service.

`INVALID_ARGUMENT` answers both: not retryable, and the party who can fix it is named.
"""

from __future__ import annotations

from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from state_service.errors import postgres_to_grpc


class _DataError(Exception):
    """asyncpg's shape for "this value cannot be that type" — the measured case."""


def _dbapi(orig: Exception) -> DBAPIError:
    """A driver error as SQLAlchemy wraps it, statement and parameters included.

    The statement matters: `str(DBAPIError)` appends it, which is how a bound value reaches a
    log line and a caller's message. The translation must read `orig`, not the wrapper.
    """
    return DBAPIError("SELECT * FROM task WHERE id = $1", ("not-a-uuid",), orig)


class TestWhoIsAtFault:
    def test_a_value_no_column_can_hold_is_the_callers(self) -> None:
        err = postgres_to_grpc(_dbapi(_DataError('invalid input for type uuid: "x"')))

        assert err is not None
        assert err.status is GRPCStatus.INVALID_ARGUMENT

    def test_the_drivers_own_words_survive(self) -> None:
        """"Internal Server Error" names no value, no column and no next step."""
        err = postgres_to_grpc(_dbapi(_DataError('invalid input for type uuid: "x"')))

        assert err is not None
        assert "uuid" in str(err.message)

    def test_the_statement_and_its_parameters_do_not(self) -> None:
        """`str(DBAPIError)` appends both. A bound value in an error message is how a secret
        reaches a log — and the caller already knows what it sent."""
        err = postgres_to_grpc(_dbapi(_DataError('invalid input for type uuid: "x"')))

        assert err is not None
        assert "SELECT" not in str(err.message)

    def test_a_datastore_that_is_down_is_ours_and_retryable(self) -> None:
        """The control on the other side: mapping everything to INVALID_ARGUMENT would stop
        callers retrying a restart they SHOULD retry."""
        err = postgres_to_grpc(OperationalError("SELECT 1", (), Exception("closed")))

        assert err is not None
        assert err.status is GRPCStatus.UNAVAILABLE

    def test_a_constraint_violation_is_ours_and_not_retryable(self) -> None:
        err = postgres_to_grpc(
            IntegrityError("INSERT …", (), Exception("duplicate key")),
        )

        assert err is not None
        assert err.status is GRPCStatus.INTERNAL


class TestWhatItMustNotTouch:
    def test_a_deliberate_grpc_error_passes_through(self) -> None:
        """A handler that refused on purpose has already chosen its status; re-wrapping it
        would replace a precise refusal with a generic one."""
        assert postgres_to_grpc(GRPCError(GRPCStatus.NOT_FOUND, "no such task")) is None

    def test_an_ordinary_exception_passes_through(self) -> None:
        """Not a database failure, so this module has nothing to say about it — and a mapper
        that answered anyway would swallow every real bug into a database-shaped status."""
        assert postgres_to_grpc(ValueError("a bug in our code")) is None
