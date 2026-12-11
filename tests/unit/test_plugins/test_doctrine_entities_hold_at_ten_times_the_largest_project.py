"""The Doctrine reader holds ten times the largest measured PHP project on both axes it grows on (ADR-204).

Each axis from `tests/scale_profile` × `HEADROOM`, each in the shape big-crm's `User` is written in — an
`#[ApiProperty(…)]` with arrays before the column, the column across lines with `options: [...]`
holding parentheses — so each run fails the way the bracket-blind pattern failed:

* entity files (`DOCTRINE_ENTITY_FILES_LARGEST`, 4) — every one a table, its relation read;
* one file's size (`PHP_FILE_BYTES_LARGEST`, 1 523 508 bytes) — the mask and the member walk are
  linear in it, and comments, strings and heredocs carrying brackets close nothing.

What this does NOT hold: the number of PHP FILES at ten times (171 010). A file that names no ORM is
skipped on a substring test before it is masked, and nothing the reader keeps grows per file, so the
entity axis carries the cross-file cost.
"""

from __future__ import annotations

import time
from pathlib import Path

from ai_council_plugins.data_layer.php_orm import parse_php_orm_files

from tests.scale_profile import DOCTRINE_ENTITY_FILES_LARGEST, HEADROOM, PHP_FILE_BYTES_LARGEST

ENTITIES = DOCTRINE_ENTITY_FILES_LARGEST * HEADROOM

#: Seconds for each axis. The reader is linear in the source it reads; the bound is there to fail a
#: quadratic walk, not to time the machine.
BUDGET_SECONDS = 30.0

_HEAD = """\
<?php

declare(strict_types=1);

namespace App\\Entity;

use Doctrine\\ORM\\Mapping as ORM;

#[ORM\\Entity]
#[ORM\\Table(name: "{table}")]
class {cls}
{{
    #[ORM\\Column(name: "id", type: "string", length: 36, options: ["fixed" => true])]
    #[ORM\\Id()]
    private string $id;
"""


def _column(k: int) -> str:
    """One column the way big-crm writes it, beside a getter whose body carries brackets of every kind."""
    return f"""
    #[ApiProperty(
        openapiContext: [
            'type' => 'string',
            'description' => 'Field {k} (see the docs)'
        ]
    )]
    #[ORM\\Column(
        name: "col_{k}",
        type: "string", # length in characters (not bytes)
        length: 255,
        nullable: true,
        options: ["comment" => "column {k} (legacy)", "collation" => "utf8_general_ci"]
    )]
    private ?string $col{k};

    public function getCol{k}(): ?string
    {{
        // a brace {{ in a comment and a paren (
        $sql = <<<SQL
            SELECT ( {k} ) FROM t WHERE a = '}}'
            SQL;
        return $this->col{k} ?? '#[ORM\\Column] private string $ghost{k};';
    }}
"""


def test_every_entity_of_ten_times_the_largest_project_is_a_table(tmp_path: Path) -> None:
    files = []
    for i in range(ENTITIES):
        relation = (
            f"\n    #[ORM\\ManyToOne(targetEntity: Entity{i - 1}::class)]\n"
            f"    #[ORM\\JoinColumn(name: 'parent_id')]\n"
            f"    private ?Entity{i - 1} $parent = null;\n"
            if i else ""
        )
        path = tmp_path / f"Entity{i}.php"
        path.write_text(_HEAD.format(table=f"table_{i}", cls=f"Entity{i}") + _column(0) + relation + "}\n")
        files.append(path)

    started = time.monotonic()
    tables = {t.name: t for t in parse_php_orm_files(files, tmp_path, "p")}
    elapsed = time.monotonic() - started

    assert len(tables) == ENTITIES, f"{len(tables)} of {ENTITIES} entities read as tables"
    assert elapsed < BUDGET_SECONDS, f"{ENTITIES} entities took {elapsed:.1f} s"
    last = tables[f"table_{ENTITIES - 1}"]
    assert {c.name for c in last.columns} == {"id", "col_0"}
    assert last.foreign_keys == [("parent_id", f"entity{ENTITIES - 2}", "id")]


def test_an_entity_ten_times_the_largest_file_keeps_every_column(tmp_path: Path) -> None:
    size = PHP_FILE_BYTES_LARGEST * HEADROOM
    parts = [_HEAD.format(table="big", cls="Big")]
    written = len(parts[0])
    k = 0
    while written < size:
        chunk = _column(k)
        parts.append(chunk)
        written += len(chunk)
        k += 1
    parts.append("}\n")
    path = tmp_path / "Big.php"
    path.write_text("".join(parts))

    started = time.monotonic()
    tables = parse_php_orm_files([path], tmp_path, "p")
    elapsed = time.monotonic() - started

    assert elapsed < BUDGET_SECONDS, f"{written} bytes took {elapsed:.1f} s"
    assert len(tables) == 1
    columns = {c.name: c for c in tables[0].columns}
    assert len(columns) == k + 1, f"{len(columns)} of {k + 1} columns kept"
    assert columns["id"].is_primary_key is True
    assert f"col_{k - 1}" in columns
