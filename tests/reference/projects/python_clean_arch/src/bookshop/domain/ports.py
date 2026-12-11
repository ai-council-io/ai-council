"""Domain ports — abstract repository interfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod

from bookshop.domain.models import Book, Order, User


class UserRepository(ABC):
    @abstractmethod
    def get_by_id(self, user_id: int) -> User | None: ...

    @abstractmethod
    def save(self, user: User) -> None: ...


class BookRepository(ABC):
    @abstractmethod
    def get_by_id(self, book_id: int) -> Book | None: ...

    @abstractmethod
    def list_all(self) -> list[Book]: ...


class OrderRepository(ABC):
    @abstractmethod
    def save(self, order: Order) -> None: ...

    @abstractmethod
    def get_by_user(self, user_id: int) -> list[Order]: ...
