"""The package that DEPENDS on ``inventory`` — the edge the gate needs versioned."""

from reporting.service import restock_report

__all__ = ["restock_report"]
