"""What the reporting package imports."""

from dataclasses import dataclass


@dataclass
class Item:
    """One stocked item."""

    sku: str
    on_hand: int
    reorder_at: int

    def needs_restock(self) -> bool:
        return self.on_hand <= self.reorder_at
