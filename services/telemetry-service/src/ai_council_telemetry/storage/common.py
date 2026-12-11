"""What every telemetry storage mixin shares: which database errors are retried, and a DML row count."""

from __future__ import annotations

from sqlalchemy.exc import OperationalError

# Circuit breaker / retry scope — transient connection failures are safe
# to retry, integrity errors are not (they shouldn't bounce).
_TRANSIENT_DB_ERRORS: tuple[type[Exception], ...] = (OperationalError,)


def _rowcount(result: object) -> int:
    """Read ``rowcount`` from a SQLAlchemy result without typing noise.

    Pyright annotates ``AsyncSession.execute`` as returning ``Result[Any]``
    but DML statements actually return ``CursorResult`` which carries
    ``rowcount``. This helper abstracts over that mismatch so the
    repository methods stay readable.
    """
    value = getattr(result, "rowcount", 0)
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0
