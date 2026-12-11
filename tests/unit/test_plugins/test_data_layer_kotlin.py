"""Unit tests for Data Layer JVM (JPA / Hibernate) ORM parser — Kotlin."""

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


class TestJpaKotlinEntities:
    def test_constructor_properties(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "User.kt", """\
            package app.model
            import jakarta.persistence.*
            @Entity
            @Table(name = "users")
            class User(
                @Id
                val id: Long,
                @Column(name = "full_name")
                val name: String,
                val email: String,
            )
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "kotlin")
        assert len(tables) == 1
        t = tables[0]
        assert t.name == "users"
        assert t.class_name == "User"
        assert t.orm == "jpa"
        assert t.class_fqn == "test::kotlin_class/app.model.User"
        cols = {c.name: c for c in t.columns}
        assert set(cols) == {"id", "full_name", "email"}
        assert cols["id"].is_primary_key is True
        assert cols["id"].data_type == "bigint"

    def test_body_properties(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Product.kt", """\
            package app.model
            import jakarta.persistence.*
            @Entity
            class Product {
                @Id
                var id: Long = 0
                var price: java.math.BigDecimal = java.math.BigDecimal.ZERO
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "kotlin")
        assert len(tables) == 1
        assert tables[0].name == "Product"
        cols = {c.name: c for c in tables[0].columns}
        assert cols["price"].data_type == "numeric"
        assert cols["id"].is_primary_key is True

    def test_many_to_one_foreign_key(self, tmp_project: Path) -> None:
        user = _write(tmp_project, "User.kt", """\
            package app.model
            import jakarta.persistence.*
            @Entity
            @Table(name = "users")
            class User(@Id val id: Long)
        """)
        order = _write(tmp_project, "Order.kt", """\
            package app.model
            import jakarta.persistence.*
            @Entity
            @Table(name = "orders")
            class Order(
                @Id
                val id: Long,
                @ManyToOne
                @JoinColumn(name = "user_id")
                val user: User,
            )
        """)
        tables = parse_jvm_orm_files([user, order], tmp_project, "test", "kotlin")
        orders = next(t for t in tables if t.name == "orders")
        col_names = {c.name for c in orders.columns}
        assert "user_id" in col_names
        assert ("user_id", "users", "id") in orders.foreign_keys

    def test_non_entity_ignored(self, tmp_project: Path) -> None:
        f = _write(tmp_project, "Helper.kt", """\
            package app.util
            class Helper(val value: String)
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "kotlin")
        assert tables == []

    def test_inferred_type_body_properties(self, tmp_project: Path) -> None:
        # petclinic-kotlin style: body properties with inferred types (``var x = ""``)
        # and NO explicit ``: Type``. A local ``val`` inside a function must NOT
        # become a column.
        f = _write(tmp_project, "Owner.kt", """\
            package app.model
            import jakarta.persistence.*
            @Entity
            @Table(name = "owners")
            class Owner {
                @Id
                var id: Long? = null
                @Column(name = "address")
                var address = ""
                var city = ""
                var active = true

                fun greet(): String {
                    val greeting = "hi"
                    return greeting
                }
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "kotlin")
        assert len(tables) == 1
        cols = {c.name: c for c in tables[0].columns}
        assert set(cols) == {"id", "address", "city", "active"}  # NOT "greeting"
        assert cols["id"].is_primary_key is True
        assert cols["id"].data_type == "bigint"
        assert cols["address"].data_type == "varchar"
        assert cols["active"].data_type == "boolean"

    def test_computed_property_and_mutable_collection_skipped(self, tmp_project: Path) -> None:
        # petclinic-kotlin patterns: a computed ``val isNew get() = …`` is NOT a
        # column, and a ``@ManyToMany var specialties: MutableSet<…>`` (with a
        # multi-line @JoinTable annotation) is collection navigation, not a column.
        f = _write(tmp_project, "Vet.kt", """\
            package app.model
            import jakarta.persistence.*
            @MappedSuperclass
            open class BaseEntity {
                @Id
                var id: Long? = null
                val isNew: Boolean
                    get() = this.id == null
            }
            @Entity
            @Table(name = "vets")
            class Vet : BaseEntity() {
                var firstName = ""
                @ManyToMany(fetch = FetchType.EAGER)
                @JoinTable(name = "vet_specialties", joinColumns = [JoinColumn(name = "vet_id")])
                var specialties: MutableSet<Specialty> = HashSet()
            }
        """)
        tables = parse_jvm_orm_files([f], tmp_project, "test", "kotlin")
        vets = next(t for t in tables if t.name == "vets")
        cols = {c.name for c in vets.columns}
        assert cols == {"id", "firstName"}          # NOT "isNew", NOT "specialties"

    def test_mapped_superclass_inheritance(self, tmp_project: Path) -> None:
        base = _write(tmp_project, "BaseEntity.kt", """\
            package app.model
            import jakarta.persistence.*
            @MappedSuperclass
            class BaseEntity {
                @Id
                var id: Long? = null
            }
        """)
        person = _write(tmp_project, "Person.kt", """\
            package app.model
            import jakarta.persistence.*
            @MappedSuperclass
            class Person : BaseEntity() {
                var firstName = ""
                var lastName = ""
            }
        """)
        owner = _write(tmp_project, "Owner.kt", """\
            package app.model
            import jakarta.persistence.*
            @Entity
            @Table(name = "owners")
            class Owner : Person() {
                @Column(name = "address")
                var address = ""
            }
        """)
        tables = parse_jvm_orm_files([base, person, owner], tmp_project, "test", "kotlin")
        owners = next(t for t in tables if t.name == "owners")
        cols = {c.name for c in owners.columns}
        # id from BaseEntity, firstName/lastName from Person, address own.
        assert cols == {"id", "firstName", "lastName", "address"}
        assert next(c for c in owners.columns if c.name == "id").is_primary_key is True
