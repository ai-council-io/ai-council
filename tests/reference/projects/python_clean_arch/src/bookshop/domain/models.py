"""Domain models."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class User:
    id: int
    name: str
    email: str


@dataclass
class Book:
    id: int
    title: str
    author: str
    price: float


@dataclass
class Order:
    id: int
    user: User
    items: list[Book] = field(default_factory=list)

    @property
    def total(self) -> float:
        return sum(book.price for book in self.items)
