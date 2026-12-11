"""Unit tests for Data Layer Python ORM parser."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ai_council_plugins.data_layer.python_orm import (
    parse_python_orm_files,
)


@pytest.fixture()
def tmp_project(tmp_path: Path) -> Path:
    return tmp_path


def _write_file(project: Path, relpath: str, content: str) -> Path:
    p = project / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


class TestSQLAlchemyParsing:
    def test_basic_model(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import String, Integer

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                name: Mapped[str] = mapped_column(String(255), nullable=False)
                email: Mapped[str] = mapped_column(String(255), nullable=False)
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.class_name == "User"
        assert t.orm == "sqlalchemy"
        assert len(t.columns) == 3

    def test_primary_key_detection(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer

            class Base(DeclarativeBase):
                pass

            class Item(Base):
                __tablename__ = "items"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                quantity: Mapped[int] = mapped_column(Integer)
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        cols = {c.name: c for c in tables[0].columns}
        assert cols["id"].is_primary_key is True
        assert cols["id"].is_nullable is False
        assert cols["quantity"].is_primary_key is False

    def test_foreign_key_detection(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer, ForeignKey

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)

            class Order(Base):
                __tablename__ = "orders"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        order = [t for t in tables if t.name == "orders"][0]
        assert len(order.foreign_keys) == 1
        assert order.foreign_keys[0] == ("user_id", "users", "id")

    def test_column_types(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import String, Integer, Float, Boolean, Text, DateTime
            from sqlalchemy.dialects.postgresql import JSONB

            class Base(DeclarativeBase):
                pass

            class Product(Base):
                __tablename__ = "products"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                name: Mapped[str] = mapped_column(String(255))
                price: Mapped[float] = mapped_column(Float)
                active: Mapped[bool] = mapped_column(Boolean)
                desc: Mapped[str] = mapped_column(Text)
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        cols = {c.name: c for c in tables[0].columns}
        assert cols["name"].data_type == "varchar"
        assert cols["price"].data_type == "float"
        assert cols["active"].data_type == "boolean"
        assert cols["desc"].data_type == "text"

    def test_skips_non_model_class(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase

            class Base(DeclarativeBase):
                pass

            class NotAModel:
                name: str = "hello"
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        assert len(tables) == 0

    def test_skips_relationship_fields(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
            from sqlalchemy import Integer

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                orders = relationship("Order")
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        assert len(tables[0].columns) == 1  # only id

    def test_multiple_models(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import String, Integer

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                name: Mapped[str] = mapped_column(String(255))

            class Book(Base):
                __tablename__ = "books"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                title: Mapped[str] = mapped_column(String(255))
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        assert len(tables) == 2
        names = {t.name for t in tables}
        assert names == {"users", "books"}

    def test_nullable_column(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer, String

            class Base(DeclarativeBase):
                pass

            class User(Base):
                __tablename__ = "users"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                bio: Mapped[str] = mapped_column(String(1000), nullable=True)
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        bio = [c for c in tables[0].columns if c.name == "bio"][0]
        assert bio.is_nullable is True

    def test_server_default(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
            from sqlalchemy import Integer, func

            class Base(DeclarativeBase):
                pass

            class Counter(Base):
                __tablename__ = "counters"
                id: Mapped[int] = mapped_column(Integer, primary_key=True)
                count: Mapped[int] = mapped_column(Integer, server_default="0")
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        count_col = [c for c in tables[0].columns if c.name == "count"][0]
        assert count_col.has_default is True


class TestDjangoORMParsing:
    def test_basic_django_model(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from django.db import models

            class Author(models.Model):
                name = models.CharField(max_length=255)
                email = models.EmailField(unique=True)

                class Meta:
                    db_table = "authors"
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "authors"
        assert t.orm == "django"
        # CharField and EmailField
        col_names = {c.name for c in t.columns}
        assert "name" in col_names
        assert "email" in col_names

    def test_django_foreign_key(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from django.db import models

            class Author(models.Model):
                name = models.CharField(max_length=255)

                class Meta:
                    db_table = "authors"

            class Book(models.Model):
                title = models.CharField(max_length=255)
                author = models.ForeignKey("Author", on_delete=models.CASCADE)

                class Meta:
                    db_table = "books"
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        book = [t for t in tables if t.name == "books"][0]
        assert len(book.foreign_keys) == 1
        assert book.foreign_keys[0] == ("author", "author", "id")

    def test_django_auto_table_name(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "models.py", """\
            from django.db import models

            class BlogPost(models.Model):
                title = models.CharField(max_length=255)
        """)
        tables = parse_python_orm_files([f], tmp_project, "test", {})
        assert tables[0].name == "blogpost"
