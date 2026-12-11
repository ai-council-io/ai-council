"""Unit tests for Data Layer TypeScript ORM parser."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ai_council_plugins.data_layer.ts_orm import parse_ts_orm_files


@pytest.fixture()
def tmp_project(tmp_path: Path) -> Path:
    return tmp_path


def _write_file(project: Path, relpath: str, content: str) -> Path:
    p = project / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


class TestPrismaParsing:
    def test_basic_prisma_model(self, tmp_project: Path) -> None:
        _write_file(tmp_project, "prisma/schema.prisma", """\
            model User {
              id    Int    @id @default(autoincrement())
              name  String
              email String @unique
            }
        """)
        tables = parse_ts_orm_files([], tmp_project, "test", {})
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "user"
        assert t.class_name == "User"
        assert t.orm == "prisma"
        cols = {c.name: c for c in t.columns}
        assert cols["id"].is_primary_key is True
        assert cols["id"].has_default is True
        assert cols["email"].is_indexed is True  # @unique

    def test_prisma_types(self, tmp_project: Path) -> None:
        _write_file(tmp_project, "prisma/schema.prisma", """\
            model Product {
              id       Int      @id @default(autoincrement())
              name     String
              price    Float
              active   Boolean  @default(true)
              created  DateTime @default(now())
              metadata Json?
            }
        """)
        tables = parse_ts_orm_files([], tmp_project, "test", {})
        cols = {c.name: c for c in tables[0].columns}
        assert cols["name"].data_type == "varchar"
        assert cols["price"].data_type == "float"
        assert cols["active"].data_type == "boolean"
        assert cols["created"].data_type == "timestamp"
        assert cols["metadata"].data_type == "jsonb"
        assert cols["metadata"].is_nullable is True

    def test_prisma_relations(self, tmp_project: Path) -> None:
        _write_file(tmp_project, "prisma/schema.prisma", """\
            model User {
              id     Int     @id @default(autoincrement())
              name   String
              orders Order[]
            }

            model Order {
              id     Int  @id @default(autoincrement())
              userId Int
              user   User @relation(fields: [userId], references: [id])
            }
        """)
        tables = parse_ts_orm_files([], tmp_project, "test", {})
        assert len(tables) == 2
        order = [t for t in tables if t.name == "order"][0]
        assert len(order.foreign_keys) == 1
        assert order.foreign_keys[0] == ("userId", "user", "id")

    def test_prisma_multiple_models(self, tmp_project: Path) -> None:
        _write_file(tmp_project, "prisma/schema.prisma", """\
            model User {
              id   Int    @id
              name String
            }

            model Book {
              id    Int    @id
              title String
            }

            model Order {
              id Int @id
            }
        """)
        tables = parse_ts_orm_files([], tmp_project, "test", {})
        assert len(tables) == 3
        names = {t.name for t in tables}
        assert names == {"user", "book", "order"}

    def test_prisma_model_to_table_name(self, tmp_project: Path) -> None:
        _write_file(tmp_project, "prisma/schema.prisma", """\
            model BlogPost {
              id    Int    @id
              title String
            }
        """)
        tables = parse_ts_orm_files([], tmp_project, "test", {})
        assert tables[0].name == "blog_post"


class TestTypeORMParsing:
    def test_basic_typeorm_entity(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "user.ts", """\
            import { Entity, PrimaryGeneratedColumn, Column } from "typeorm";

            @Entity("users")
            export class User {
              @PrimaryGeneratedColumn()
              id: number;

              @Column()
              name: string;

              @Column()
              email: string;
            }
        """)
        tables = parse_ts_orm_files([f], tmp_project, "test", {})
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.class_name == "User"
        assert t.orm == "typeorm"
        cols = {c.name: c for c in t.columns}
        assert cols["id"].is_primary_key is True
        assert cols["name"].data_type == "varchar"

    def test_typeorm_auto_table_name(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "blog-post.ts", """\
            import { Entity, PrimaryGeneratedColumn, Column } from "typeorm";

            @Entity()
            export class BlogPost {
              @PrimaryGeneratedColumn()
              id: number;

              @Column()
              title: string;
            }
        """)
        tables = parse_ts_orm_files([f], tmp_project, "test", {})
        assert tables[0].name == "blog_post"

    def test_typeorm_relations(self, tmp_project: Path) -> None:
        f = _write_file(tmp_project, "order.ts", """\
            import { Entity, PrimaryGeneratedColumn, Column, ManyToOne } from "typeorm";
            import { User } from "./user";

            @Entity("orders")
            export class Order {
              @PrimaryGeneratedColumn()
              id: number;

              @ManyToOne(() => User)
              user: User;
            }
        """)
        tables = parse_ts_orm_files([f], tmp_project, "test", {})
        order = tables[0]
        assert len(order.foreign_keys) == 1
        assert order.foreign_keys[0] == ("userId", "user", "id")
