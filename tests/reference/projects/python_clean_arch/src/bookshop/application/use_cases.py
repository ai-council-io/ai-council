"""Application use cases.

Intentional architecture violation for the reference fixture: imports a
concrete class from ``infrastructure``.  This is what L4/L8 layer-violation
detection is supposed to catch (application must depend only on domain
abstractions, not on infrastructure implementations) and what creates the
application↔infrastructure cycle paired with the back-import in
``infrastructure.persistence``.
"""

from __future__ import annotations

from bookshop.domain.models import Order
from bookshop.domain.ports import BookRepository, OrderRepository, UserRepository
from bookshop.infrastructure.persistence import (
    InMemoryOrderRepository,  # noqa: F401  -- intentional layer violation for L4/L8 detection
)


class CreateOrder:
    def __init__(
        self,
        user_repo: UserRepository,
        book_repo: BookRepository,
        order_repo: OrderRepository,
    ) -> None:
        self.user_repo = user_repo
        self.book_repo = book_repo
        self.order_repo = order_repo

    def execute(self, user_id: int, book_ids: list[int]) -> Order:
        user = self.user_repo.get_by_id(user_id)
        if user is None:
            msg = f"User {user_id} not found"
            raise ValueError(msg)

        books = [self.book_repo.get_by_id(bid) for bid in book_ids]
        order = Order(id=1, user=user, items=[b for b in books if b is not None])
        self.order_repo.save(order)
        return order

class ListBooks:
    def __init__(self, book_repo: BookRepository) -> None:
        self.book_repo = book_repo

    def execute(self) -> list[dict]:
        return [{"title": b.title, "price": b.price} for b in self.book_repo.list_all()]
