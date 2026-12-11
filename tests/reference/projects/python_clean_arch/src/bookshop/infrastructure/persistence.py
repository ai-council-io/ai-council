"""Infrastructure persistence — in-memory repository implementations.

Intentional cycle for the reference fixture: this module imports a name from
``application.use_cases`` while ``application.use_cases`` imports a class
from this module.  L8 cycle-detection is expected to flag the
application↔infrastructure loop.

The back-edge is declared under ``TYPE_CHECKING`` so Python does not actually
execute the circular import — but tree-sitter parses the import statement
either way and records the IMPORTS edge that L2/L8 need.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from bookshop.domain.models import Book, Order, User
from bookshop.domain.ports import BookRepository, OrderRepository, UserRepository

if TYPE_CHECKING:
    from bookshop.application.use_cases import (
        CreateOrder,  # noqa: F401  -- closes the intentional application↔infrastructure cycle for L8
    )


class InMemoryUserRepository(UserRepository):
    def __init__(self) -> None:
        self._users: dict[int, User] = {}

    def get_by_id(self, user_id: int) -> User | None:
        return self._users.get(user_id)

    def save(self, user: User) -> None:
        self._users[user.id] = user


class InMemoryBookRepository(BookRepository):
    def __init__(self) -> None:
        self._books: dict[int, Book] = {}

    def get_by_id(self, book_id: int) -> Book | None:
        return self._books.get(book_id)

    def list_all(self) -> list[Book]:
        return list(self._books.values())


class InMemoryOrderRepository(OrderRepository):
    def __init__(self) -> None:
        self._orders: list[Order] = []

    def save(self, order: Order) -> None:
        self._orders.append(order)

    def get_by_user(self, user_id: int) -> list[Order]:
        return [o for o in self._orders if o.user.id == user_id]


__all__ = [
    "InMemoryBookRepository",
    "InMemoryOrderRepository",
    "InMemoryUserRepository",
]
