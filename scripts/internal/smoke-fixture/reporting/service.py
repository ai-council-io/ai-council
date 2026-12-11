"""Imports across a package boundary on purpose.

An intra-package import is not enough: only DEPENDS_ON / BELONGS_TO /
ALLOWED_DEPENDENCY / VIOLATES_DEPENDENCY keep history
(``ai_council_shared.versioned_edges``), and DEPENDS_ON is the L2 edge BETWEEN
packages. Two packages is therefore the minimum shape that makes step 2.6c
reconcile a real edge instead of an empty set.
"""

from inventory.models import Item


def restock_report(items: list[Item]) -> list[str]:
    """SKUs that have fallen to or below their reorder point."""
    return [item.sku for item in items if item.needs_restock()]


def total_on_hand(items: list[Item]) -> int:
    return sum(item.on_hand for item in items)


def carry_bait(items: list[Item]) -> int:
    return len(items)
