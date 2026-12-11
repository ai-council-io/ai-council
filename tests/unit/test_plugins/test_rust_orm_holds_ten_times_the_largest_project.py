"""The Rust ORM reader holds ten times the most tables measured in one project, in both ORMs it reads.

The axis is `TABLES_IN_ONE_PROJECT_LARGEST` (229, huge-crm) × `HEADROOM`, in the shape each ORM is written
in — what grows with it is the cross-reference the reader resolves per table:

* Diesel: every table in one `schema.rs`, chained by `joinable!` to the one before it, and a model
  struct per table in `models.rs` naming its table through `#[diesel(table_name = …)]`;
* SeaORM: an entity module per table, its `Relation` enum `belongs_to` the module before it — a key
  the reader resolves by finding that module's `Relation` and the entity it names.

Seen red 2026-11-17 on a reader that also read every SeaORM entity as a Diesel model: 6 870 tables
for 4 580 declarations, hidden by a check keyed on the table's name.

What this does NOT hold: one file's size (a file is parsed once, by the tree-sitter reader L3 uses);
and the time bound does not catch a per-entity walk over every file at this volume. Such a walk read
the 4 580 tables in 1.6 s and three times as many in 15.7 s; the reader now indexes what it looks up
(1.3 s and 3.5 s), and only a volume past ten times would show the difference.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.data_layer.rust_orm import parse_rust_orm_files
from ai_council_plugins.l1_structure.rust import RustStructurePlugin

from tests.scale_profile import HEADROOM, TABLES_IN_ONE_PROJECT_LARGEST

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.data_layer.python_orm import TableInfo

TABLES = TABLES_IN_ONE_PROJECT_LARGEST * HEADROOM

#: Seconds for L1 and the reader, measured 2026-11-17 at 2.8 s. A bound on a reader that would hang,
#: not a timing of the machine.
BUDGET_SECONDS = 20.0


def _diesel(root: Path) -> None:
    tables = "".join(
        f"diesel::table! {{\n    t{i} (id) {{\n        id -> Int4,\n        parent_id -> Nullable<Int4>,\n    }}\n}}\n"
        for i in range(TABLES)
    )
    joins = "".join(f"diesel::joinable!(t{i} -> t{i - 1} (parent_id));\n" for i in range(1, TABLES))
    models = "use diesel::prelude::*;\n" + "".join(
        f"#[derive(Queryable)]\n#[diesel(table_name = crate::schema::t{i})]\npub struct T{i} {{\n    pub id: i32,\n}}\n"
        for i in range(TABLES)
    )
    (root / "src/schema.rs").write_text(tables + joins)
    (root / "src/models.rs").write_text(models)


def _sea_orm_entity(i: int) -> str:
    parent = f"super::e{i - 1}"
    relation = (
        f'    #[sea_orm(belongs_to = "{parent}::Entity", from = "Column::ParentId", to = "{parent}::Column::Id")]\n'
        "    Parent,\n"
        if i else ""
    )
    return (
        "use sea_orm::entity::prelude::*;\n\n"
        "#[derive(Clone, Debug, PartialEq, DeriveEntityModel)]\n"
        f'#[sea_orm(table_name = "e{i}")]\n'
        "pub struct Model {\n    #[sea_orm(primary_key)]\n    pub id: i32,\n    pub parent_id: Option<i32>,\n}\n\n"
        f"#[derive(Copy, Clone, Debug, EnumIter, DeriveRelation)]\npub enum Relation {{\n{relation}}}\n"
    )


def _sea_orm(root: Path) -> None:
    (root / "src/entities").mkdir()
    (root / "src/entities/mod.rs").write_text("".join(f"pub mod e{i};\n" for i in range(TABLES)))
    for i in range(TABLES):
        (root / f"src/entities/e{i}.rs").write_text(_sea_orm_entity(i))


def _read(root: Path) -> list[TableInfo]:
    files = sorted(root.rglob("*.rs"))
    l1 = RustStructurePlugin().analyze_structure(context=AnalysisContext("p", root, Language.RUST, files))
    assert l1 is not None
    return parse_rust_orm_files(files, root, "p", l1.metadata)


def _project(root: Path) -> None:
    (root / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text('[package]\nname = "big"\n')
    (root / "src/lib.rs").write_text("pub mod schema;\npub mod models;\npub mod entities;\n")


def test_ten_times_the_largest_project_s_tables_are_read_with_their_keys(tmp_path: Path) -> None:
    _project(tmp_path)
    _diesel(tmp_path)
    _sea_orm(tmp_path)

    started = time.monotonic()
    read = _read(tmp_path)
    elapsed = time.monotonic() - started

    tables = {t.name: t for t in read}
    assert len(read) == len(tables) == 2 * TABLES, f"{len(read)} read, {len(tables)} names, of {2 * TABLES}"
    last_diesel, last_entity = tables[f"t{TABLES - 1}"], tables[f"e{TABLES - 1}"]
    assert last_diesel.foreign_keys == [("parent_id", f"t{TABLES - 2}", "id")]
    assert last_diesel.class_fqn == f"p::rust_class/big.models.T{TABLES - 1}"
    assert last_entity.foreign_keys == [("parent_id", f"e{TABLES - 2}", "id")]
    assert last_entity.class_fqn == f"p::rust_class/big.entities.e{TABLES - 1}.Model"
    assert elapsed < BUDGET_SECONDS, f"{2 * TABLES} tables took {elapsed:.1f} s"
