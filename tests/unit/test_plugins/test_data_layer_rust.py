"""Rust ORM tables: Diesel's `table!` schema and SeaORM's entities, through the real data layer and L1."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.data_layer.plugin import DataLayerPlugin
from ai_council_plugins.data_layer.rust_orm import parse_rust_orm_files
from ai_council_plugins.l1_structure.rust import RustStructurePlugin

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.data_layer.python_orm import TableInfo

_CARGO = {"Cargo.toml": '[package]\nname = "app"\n'}

_DIESEL_SCHEMA = """\
diesel::table! {
    users (id) {
        id -> Int4,
        name -> Varchar,
        email -> Nullable<Text>,
    }
}

diesel::table! {
    posts (id) {
        id -> Int4,
        user_id -> Int4,
        title -> Varchar,
    }
}

table! {
    memberships (user_id, group_id) {
        user_id -> Int4,
        group_id -> Int4,
    }
}

diesel::joinable!(posts -> users (user_id));
diesel::allow_tables_to_appear_in_same_query!(posts, users);
"""

_DIESEL_MODELS = """\
use diesel::prelude::*;

#[derive(Queryable, Selectable)]
#[diesel(table_name = crate::schema::users)]
pub struct User {
    pub id: i32,
    pub name: String,
}

#[derive(Insertable)]
#[diesel(table_name = audit_log)]
pub struct AuditEntry {
    pub id: i64,
    pub note: Option<String>,
}

pub struct NotATable {
    pub id: i32,
}
"""

_SEA_CAKE = """\
use sea_orm::entity::prelude::*;

#[derive(Clone, Debug, PartialEq, DeriveEntityModel)]
#[sea_orm(table_name = "cake")]
pub struct Model {
    #[sea_orm(primary_key)]
    pub id: i32,
    pub name: String,
    pub fruit_id: Option<i32>,
}

#[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]
pub enum Relation {
    #[sea_orm(
        belongs_to = "super::fruit::Entity",
        from = "Column::FruitId",
        to = "super::fruit::Column::Id"
    )]
    Fruit,
}
"""

_SEA_FRUIT = """\
use sea_orm::entity::prelude::*;

#[derive(Clone, Debug, PartialEq, DeriveEntityModel)]
#[sea_orm(table_name = "fruit")]
pub struct Model {
    #[sea_orm(primary_key)]
    pub id: i32,
}
"""


def _project(tmp_path: Path, files: dict[str, str]) -> tuple[list[Path], AnalysisResult]:
    paths = []
    for rel, text in {**_CARGO, **files}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix == ".rs":
            paths.append(path)
    l1 = RustStructurePlugin().analyze_structure(context=AnalysisContext("p", tmp_path, Language.RUST, sorted(paths)))
    assert l1 is not None
    return sorted(paths), l1


def _tables(tmp_path: Path, files: dict[str, str]) -> dict[str, TableInfo]:
    paths, l1 = _project(tmp_path, files)
    return {t.name: t for t in parse_rust_orm_files(paths, tmp_path, "p", l1.metadata)}


def test_a_diesel_schema_declares_its_tables_and_keys(tmp_path: Path) -> None:
    tables = _tables(tmp_path, {"src/lib.rs": "pub mod schema;\n", "src/schema.rs": _DIESEL_SCHEMA})

    assert set(tables) == {"users", "posts", "memberships"}
    users = {c.name: c for c in tables["users"].columns}
    assert [(c.name, c.data_type, c.is_primary_key, c.is_nullable) for c in users.values()] == [
        ("id", "Int4", True, False), ("name", "Varchar", False, False), ("email", "Text", False, True),
    ]
    assert {c.name for c in tables["memberships"].columns if c.is_primary_key} == {"user_id", "group_id"}
    assert tables["posts"].foreign_keys == [("user_id", "users", "id")]
    assert {t.orm for t in tables.values()} == {"diesel"}
    assert tables["users"].source_path == "src/schema.rs"


def test_a_diesel_model_maps_to_the_table_it_names(tmp_path: Path) -> None:
    tables = _tables(tmp_path, {
        "src/lib.rs": "pub mod schema;\npub mod models;\n",
        "src/schema.rs": _DIESEL_SCHEMA, "src/models.rs": _DIESEL_MODELS,
    })

    assert tables["users"].class_fqn == "p::rust_class/app.models.User"
    assert [c.name for c in tables["users"].columns] == ["id", "name", "email"], "the schema's columns stand"
    audit = tables["audit_log"]
    assert audit.class_fqn == "p::rust_class/app.models.AuditEntry"
    assert [(c.name, c.is_nullable) for c in audit.columns] == [("id", False), ("note", True)], (
        "a model whose table no schema here declares is read from its own fields"
    )
    assert "NotATable" not in {t.class_name for t in tables.values()}


def test_a_sea_orm_entity_is_a_table_with_its_relation(tmp_path: Path) -> None:
    tables = _tables(tmp_path, {
        "src/lib.rs": "pub mod entities;\n",
        "src/entities/mod.rs": "pub mod cake;\npub mod fruit;\n",
        "src/entities/cake.rs": _SEA_CAKE, "src/entities/fruit.rs": _SEA_FRUIT,
    })

    cake = tables["cake"]
    assert (cake.orm, cake.class_fqn) == ("sea-orm", "p::rust_class/app.entities.cake.Model")
    assert [(c.name, c.is_primary_key, c.is_nullable) for c in cake.columns] == [
        ("id", True, False), ("name", False, False), ("fruit_id", False, True),
    ]
    assert cake.foreign_keys == [("fruit_id", "fruit", "id")]


def test_each_declaration_is_one_table_of_its_own_orm(tmp_path: Path) -> None:
    """`#[sea_orm(table_name = …)]` names a table too — of SeaORM, not a Diesel model's table."""
    paths, l1 = _project(tmp_path, {
        "src/lib.rs": "pub mod schema;\npub mod models;\npub mod entities;\n",
        "src/schema.rs": _DIESEL_SCHEMA, "src/models.rs": _DIESEL_MODELS,
        "src/entities/mod.rs": "pub mod cake;\npub mod fruit;\n",
        "src/entities/cake.rs": _SEA_CAKE, "src/entities/fruit.rs": _SEA_FRUIT,
    })

    read = parse_rust_orm_files(paths, tmp_path, "p", l1.metadata)

    assert sorted((t.orm, t.name) for t in read) == [
        ("diesel", "audit_log"), ("diesel", "memberships"), ("diesel", "posts"), ("diesel", "users"),
        ("sea-orm", "cake"), ("sea-orm", "fruit"),
    ]


def test_the_data_layer_writes_rust_tables_and_their_models(tmp_path: Path) -> None:
    paths, l1 = _project(tmp_path, {
        "src/lib.rs": "pub mod schema;\npub mod models;\n",
        "src/schema.rs": _DIESEL_SCHEMA, "src/models.rs": _DIESEL_MODELS,
    })
    result = DataLayerPlugin().analyze_data_layer(context=AnalysisContext(
        "p", tmp_path, Language.RUST, paths, previous_results={"L1_structure": l1},
    ))

    assert result is not None
    tables = {n.properties["name"] for n in result.nodes if n.label == "Table"}
    assert {"users", "posts", "memberships", "audit_log"} <= tables
    maps_to = {(e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "MAPS_TO"}
    assert ("p::rust_class/app.models.User", "p::table/users") in maps_to
