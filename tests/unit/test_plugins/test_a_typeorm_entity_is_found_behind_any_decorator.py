"""A TypeORM entity is read whatever decorators stand around it (ADR-204).

The same defect as the JPA parser had on keycloak, found by reading `ts_orm.py` rather than on a
project (no TypeORM project on the stand): the entity pattern required `class` right after
`@Entity(…)` and read every decorator argument up to its first `)`, and the table and column
names were taken from the FIRST quoted word of the argument, whatever key it belonged to.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from ai_council_plugins.data_layer.python_orm import TableInfo
from ai_council_plugins.data_layer.ts_orm import parse_ts_orm_files


def _tables(project: Path, relpath: str, content: str) -> dict[str, TableInfo]:
    path = project / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    return {t.name: t for t in parse_ts_orm_files([path], project, "p", {})}


class TestTheTableName:
    def test_the_name_key_names_the_table_not_the_first_string(self, tmp_path: Path) -> None:
        tables = _tables(tmp_path, "user.entity.ts", """\
            import { Entity, PrimaryGeneratedColumn } from "typeorm";
            @Entity({ schema: "public", name: "users" })
            export class User {
              @PrimaryGeneratedColumn()
              id: number;
            }
        """)
        assert set(tables) == {"users"}


class TestTheEntityBehindOtherDecorators:
    def test_a_decorator_between_entity_and_class(self, tmp_path: Path) -> None:
        tables = _tables(tmp_path, "order.entity.ts", """\
            import { Entity, PrimaryGeneratedColumn, Column, Unique, Index } from "typeorm";
            @Entity("orders")
            @Unique(["code"])
            @Index(["createdAt", "code"])
            export class Order {
              @PrimaryGeneratedColumn()
              id: number;

              @Column()
              code: string;
            }
        """)
        assert set(tables) == {"orders"}
        assert {c.name for c in tables["orders"].columns} == {"id", "code"}


class TestTheColumnDecorator:
    def test_an_argument_with_parentheses_of_its_own(self, tmp_path: Path) -> None:
        tables = _tables(tmp_path, "code.entity.ts", """\
            import { Entity, PrimaryGeneratedColumn, Column } from "typeorm";
            @Entity("codes")
            export class Code {
              @PrimaryGeneratedColumn()
              id: number;

              @Column({ type: "varchar", transformer: { to: (v: string) => v.trim(), from: (v: string) => v } })
              code!: string;
            }
        """)
        columns = {c.name: c for c in tables["codes"].columns}
        assert set(columns) == {"id", "code"}
        assert columns["code"].data_type == "varchar"

    def test_the_name_and_type_keys_are_read_by_key(self, tmp_path: Path) -> None:
        tables = _tables(tmp_path, "person.entity.ts", """\
            import { Entity, PrimaryGeneratedColumn, Column } from "typeorm";
            @Entity("people")
            export class Person {
              @PrimaryGeneratedColumn()
              id: number;

              @Column({ name: "full_name", type: "text", nullable: true })
              fullName: string;
            }
        """)
        columns = {c.name: c for c in tables["people"].columns}
        assert set(columns) == {"id", "full_name"}
        assert columns["full_name"].data_type == "text"
        assert columns["full_name"].is_nullable
