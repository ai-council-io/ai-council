"""A PHP table's MAPS_TO edge starts at the class node L3 writes, whatever namespace the class is in.

The data layer named an ORM class itself — `php_class/{namespace}.{Class}`, the namespace read from
`namespace X;` only — while L3 names a class by `_php_names.php_entity_name` (ADR-197): `ns.Name`,
or `Name@<hash of its file's path>` in the global namespace, and it reads `namespace X { }` too.
So a model in the global namespace, and one under a braced namespace, mapped to a node that no
layer writes. The expectation is derived from the producer: L3 runs over the same files, and the
edge must land on one of the classes it wrote. The namespaced entity is the control the old naming
already got right.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from ai_council_plugins.context import Language
from ai_council_plugins.runner import run_analysis

FILES = {
    "src/Entity/Order.php": """\
        <?php
        namespace App\\Entity;
        use Doctrine\\ORM\\Mapping as ORM;
        #[ORM\\Entity]
        class Order { #[ORM\\Id] #[ORM\\Column] private int $id; }
    """,
    "legacy/Invoice.php": """\
        <?php
        use Doctrine\\ORM\\Mapping as ORM;
        #[ORM\\Entity]
        class Invoice { #[ORM\\Id] #[ORM\\Column] private int $id; }
    """,
    "billing/Payment.php": """\
        <?php
        namespace Billing {
            use Doctrine\\ORM\\Mapping as ORM;
            #[ORM\\Entity]
            class Payment { #[ORM\\Id] #[ORM\\Column] private int $id; }
        }
    """,
    "legacy/Note.php": """\
        <?php
        use Illuminate\\Database\\Eloquent\\Model;
        class Note extends Model { protected $fillable = ['body']; }
    """,
}


def test_every_maps_to_edge_starts_at_a_class_l3_wrote(tmp_path: Path) -> None:
    for relpath, content in FILES.items():
        path = tmp_path / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content))

    results = run_analysis(tmp_path, "p", [Language.PHP], layers=["L1", "L3", "Data"])

    classes = {n.fqn for n in results["L3_metrics"].nodes if n.label == "Class"}
    sources = {e.source_fqn for e in results["data_layer"].edges if e.edge_type == "MAPS_TO"}
    assert len(sources) == len(FILES), f"every model maps to its table: {sorted(sources)}"
    assert sources - classes == set(), f"L3 wrote {sorted(classes)}"
