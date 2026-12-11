"""A JPA entity is a table whatever annotations stand around it (ADR-204).

Measured 2026-10-13 on keycloak: `parse_jvm_orm_files` found 52 tables where the sources declare
77 with `@Table(name=…)`. The class pattern read an annotation's argument up to its FIRST `)`, so
`@NamedQueries({ @NamedQuery(name="…", query="…") })` broke the annotation chain, the match
restarted at `public class RealmEntity`, and the class signature carried neither `@Entity` nor
`@Table` — REALM, CLIENT, USER_ENTITY and 24 more tables silently stopped being tables.

The same measurement found two member defects: `static final` constants were read as columns
(8 on keycloak), and a field annotation spanning lines was dropped (45 on keycloak — all on
collections there, so no key was lost yet; on a `@ManyToOne` it loses the foreign key).
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from ai_council_plugins.data_layer.jvm_orm import parse_jvm_orm_files
from ai_council_plugins.data_layer.python_orm import TableInfo


def _write(project: Path, relpath: str, content: str) -> Path:
    path = project / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    return path


def _tables(project: Path, *files: Path, language: str = "java") -> dict[str, TableInfo]:
    return {t.name: t for t in parse_jvm_orm_files(list(files), project, "p", language)}


# The head of keycloak's RealmEntity, verbatim in shape: the table comes first, the entity
# second, and a multi-line @NamedQueries whose queries carry parentheses of their own.
REALM = """\
    package org.keycloak.models.jpa.entities;

    import jakarta.persistence.*;

    @Table(name="REALM")
    @Entity
    @NamedQueries({
        @NamedQuery(name="getAllRealmIds", query="select realm.id from RealmEntity realm"),
        @NamedQuery(name="getRealmIdByName", query="select realm.id from RealmEntity realm where realm.name = :name"),
        @NamedQuery(name="countRealms", query="select count(realm) from RealmEntity realm")
    })
    public class RealmEntity {
        public static final int SESSION_BUCKET_COUNT = 10;
        @Id
        @Column(name="ID", length = 36)
        protected String id;

        @Column(name="NAME", unique = true)
        protected String name;

        protected transient String cachedDisplayName;

        public String getId() {
            return id;
        }
    }
"""


class TestAnnotationsWithParenthesesOfTheirOwn:
    def test_named_queries_after_table_and_entity(self, tmp_path: Path) -> None:
        tables = _tables(tmp_path, _write(tmp_path, "RealmEntity.java", REALM))
        assert "REALM" in tables, f"found {sorted(tables)}"

    def test_named_queries_before_table_and_entity(self, tmp_path: Path) -> None:
        f = _write(tmp_path, "ClientEntity.java", """\
            package org.keycloak.models.jpa.entities;
            @NamedQueries({
                @NamedQuery(name="findClientId", query="select c.id from ClientEntity c where c.clientId = :id"),
                @NamedQuery(name="search", query="select c.id from ClientEntity c where lower(c.clientId) = lower(:id)")
            })
            @Table(name="CLIENT", uniqueConstraints = {@UniqueConstraint(columnNames = {"REALM_ID", "CLIENT_ID"})})
            @Entity
            public class ClientEntity {
                @Id
                @Column(name="ID", length = 36)
                private String id;
            }
        """)
        assert set(_tables(tmp_path, f)) == {"CLIENT"}

    def test_a_parenthesis_inside_a_comment_between_annotations(self, tmp_path: Path) -> None:
        f = _write(tmp_path, "UserEntity.java", """\
            package org.keycloak.models.jpa.entities;
            @Entity
            // users (and service accounts) live here :)
            /* a closing ) in a block comment */
            @Table(name="USER_ENTITY")
            public class UserEntity {
                @Id
                protected String id;
            }
        """)
        assert set(_tables(tmp_path, f)) == {"USER_ENTITY"}

    def test_a_kotlin_table_with_nested_arguments(self, tmp_path: Path) -> None:
        f = _write(tmp_path, "Owner.kt", """\
            package app.model
            import jakarta.persistence.*

            @Entity
            @Table(name = "owners", uniqueConstraints = [UniqueConstraint(columnNames = ["first_name", "last_name"])])
            class Owner(
                @Id val id: Long,
                @Column(name = "first_name", columnDefinition = "varchar(80)") val firstName: String,
            )
        """)
        tables = _tables(tmp_path, f, language="kotlin")
        assert set(tables) == {"owners"}
        columns = {c.name: c for c in tables["owners"].columns}
        assert set(columns) == {"id", "first_name"}
        assert columns["id"].is_primary_key


class TestWhatJpaNamesATable:
    def test_the_entity_name_is_the_default_table_name(self, tmp_path: Path) -> None:
        f = _write(tmp_path, "Realm.java", """\
            package com.acme.provider.legacy.jpa.entity;
            @Entity(name = "LegacyRealm")
            public class Realm {
                @Id
                private String id;
            }
        """)
        assert set(_tables(tmp_path, f)) == {"LegacyRealm"}

    def test_without_any_name_the_class_names_the_table(self, tmp_path: Path) -> None:
        f = _write(tmp_path, "Realm.java", """\
            package com.acme.provider.legacy.jpa.entity;
            @Entity
            public class Realm {
                @Id
                private String id;
            }
        """)
        assert set(_tables(tmp_path, f)) == {"Realm"}

    def test_a_nested_key_class_is_not_a_table(self, tmp_path: Path) -> None:
        f = _write(tmp_path, "CompositeRoleEntity.java", """\
            package org.keycloak.models.jpa.entities;
            @Entity
            @Table(name="COMPOSITE_ROLE")
            @IdClass(CompositeRoleEntity.Key.class)
            public class CompositeRoleEntity {
                @Id
                @Column(name="COMPOSITE")
                private String parentRoleId;

                public static class Key implements java.io.Serializable {
                    private String parentRoleId;
                }
            }
        """)
        assert set(_tables(tmp_path, f)) == {"COMPOSITE_ROLE"}


class TestWhatJpaPersists:
    def test_constants_and_transient_fields_are_not_columns(self, tmp_path: Path) -> None:
        realm = _tables(tmp_path, _write(tmp_path, "RealmEntity.java", REALM))["REALM"]
        columns = {c.name for c in realm.columns}
        assert columns == {"ID", "NAME"}, (
            "a static field belongs to the class and a transient one is never stored — JPA "
            f"persists neither; got {sorted(columns)}"
        )

    def test_a_join_column_written_over_several_lines_keeps_the_foreign_key(
        self, tmp_path: Path,
    ) -> None:
        realm = _write(tmp_path, "RealmEntity.java", REALM)
        client = _write(tmp_path, "ClientEntity.java", """\
            package org.keycloak.models.jpa.entities;
            @Entity
            @Table(name="CLIENT")
            public class ClientEntity {
                @Id
                @Column(name="ID", length = 36)
                private String id;

                @ManyToOne(fetch = FetchType.LAZY)
                @JoinColumn(name = "REALM_ID",
                            nullable = false)
                private RealmEntity realm;
            }
        """)
        table = _tables(tmp_path, realm, client)["CLIENT"]
        assert ("REALM_ID", "REALM", "id") in table.foreign_keys
        assert "realm" not in {c.name for c in table.columns}
