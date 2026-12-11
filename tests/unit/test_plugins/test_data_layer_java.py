"""Unit tests for Data Layer JVM (JPA / Hibernate) ORM parser — Java."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
from ai_council_plugins.data_layer.jvm_orm import parse_jvm_orm_files


@pytest.fixture()
def tmp_project(tmp_path: Path) -> Path:
    return tmp_path


def _write(project: Path, relpath: str, content: str) -> Path:
    p = project / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(textwrap.dedent(content))
    return p


class TestJpaEntities:
    def test_entity_with_table_and_column(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "User.java", """\
            package app.model;
            import jakarta.persistence.*;
            @Entity
            @Table(name = "users")
            public class User {
                @Id
                private Long id;
                @Column(name = "full_name")
                private String name;
                private String email;
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "java")
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.class_name == "User"
        assert t.orm == "jpa"
        assert t.class_fqn == "test::java_class/app.model.User"
        cols = {c.name: c for c in t.columns}
        assert set(cols) == {"id", "full_name", "email"}
        assert cols["id"].is_primary_key is True
        assert cols["id"].data_type == "bigint"
        assert cols["email"].data_type == "varchar"

    def test_entity_without_table_uses_class_name(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Product.java", """\
            package app.model;
            import jakarta.persistence.Entity;
            import jakarta.persistence.Id;
            @Entity
            public class Product {
                @Id
                private Long id;
                private java.math.BigDecimal price;
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "java")
        assert len(tables) == 1
        assert tables[0].name == "Product"
        cols = {c.name: c for c in tables[0].columns}
        assert cols["price"].data_type == "numeric"

    def test_many_to_one_foreign_key(self, tmp_project: Path) -> None:
        user = _write(tmp_project, "User.java", """\
            package app.model;
            import jakarta.persistence.*;
            @Entity
            @Table(name = "users")
            public class User {
                @Id
                private Long id;
            }
        """)
        order = _write(tmp_project, "Order.java", """\
            package app.model;
            import jakarta.persistence.*;
            @Entity
            @Table(name = "orders")
            public class Order {
                @Id
                private Long id;
                @ManyToOne
                @JoinColumn(name = "user_id")
                private User user;
            }
        """)
        tables = parse_jvm_orm_files([user, order], tmp_project, "test", "java")
        orders = next(t for t in tables if t.name == "orders")
        col_names = {c.name for c in orders.columns}
        assert "user_id" in col_names
        assert ("user_id", "users", "id") in orders.foreign_keys

    def test_transient_and_collection_skipped(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Cart.java", """\
            package app.model;
            import java.util.List;
            import jakarta.persistence.*;
            @Entity
            public class Cart {
                @Id
                private Long id;
                @Transient
                private String cache;
                @OneToMany
                private List<Item> items;
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "java")
        cols = {c.name for c in tables[0].columns}
        assert cols == {"id"}

    def test_non_entity_ignored(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Helper.java", """\
            package app.util;
            public class Helper {
                private String value;
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "java")
        assert tables == []

    def test_mapped_superclass_inheritance(self, tmp_project: Path) -> None:
        # petclinic style: an entity whose scalar fields live in a @MappedSuperclass
        # chain (Owner -> Person -> BaseEntity) must still get all inherited columns.
        base = _write(tmp_project, "BaseEntity.java", """\
            package app.model;
            import jakarta.persistence.*;
            @MappedSuperclass
            public class BaseEntity {
                @Id
                private Long id;
            }
        """)
        person = _write(tmp_project, "Person.java", """\
            package app.model;
            import jakarta.persistence.*;
            @MappedSuperclass
            public class Person extends BaseEntity {
                private String firstName;
                private String lastName;
            }
        """)
        owner = _write(tmp_project, "Owner.java", """\
            package app.model;
            import jakarta.persistence.*;
            @Entity
            @Table(name = "owners")
            public class Owner extends Person {
                @Column(name = "address")
                private String address;
            }
        """)
        tables = parse_jvm_orm_files([base, person, owner], tmp_project, "test", "java")
        owners = next(t for t in tables if t.name == "owners")
        cols = {c.name for c in owners.columns}
        assert cols == {"id", "firstName", "lastName", "address"}
        assert next(c for c in owners.columns if c.name == "id").is_primary_key is True
