"""API routes — depends on the application layer per Clean Architecture."""

from __future__ import annotations

from bookshop.application.use_cases import CreateOrder, ListBooks


def create_order_endpoint(
    use_case: CreateOrder, user_id: int, book_ids: list[int],
) -> dict:
    """Create order endpoint."""
    order = use_case.execute(user_id, book_ids)
    return {"order_id": order.id, "user_id": user_id, "book_ids": book_ids}


def list_books_endpoint(use_case: ListBooks) -> list[dict]:
    """List books endpoint."""
    return use_case.execute()
