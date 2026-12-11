"""The namespace of a PHP file, and the class name a file is found by — one rule for every layer.

## What it does not do

It gives a file ONE namespace, its first: a file declaring `namespace A { } namespace B { }` is keyed
under `A`, and what `B` declares is still named `B\\...` by L3, which reads each block. A `namespace`
line inside a heredoc or a comment that starts the line would be read as a declaration.

## What it does

A PHPFile node is named by the file's path, as every language names its files: L1 keys `file_fqns` by
it, and L3 finds the file's node by it. A file that declares a namespace is also found by the class the
convention of one class per file puts in it, `{namespace}.{stem}` (`php_file_name`) — what L2 resolves a
`use` to. Three copies of the namespace rule used to disagree — L1 and L2 read only `namespace X;`, L3
read the syntax tree and also found `namespace X { }` — so a file with a braced namespace got no L3 node
at all. And files were NAMED `{namespace}.{stem}`, so files sharing it were one node, and L3 hung every
such file's classes on the last of them: measured 2026-10-01, the 192 `ru_ru.lang.php` of one SugarCRM
in the global namespace (3 139 rows of big-crm, 3 499 of huge-crm written into another file's), and three
copies of one migration template in `namespace DoctrineMigration`. C# had the same defect (ADR-037).
"""

from __future__ import annotations

import re

_NAMESPACE_RE = re.compile(r"^\s*namespace\s+([\w\\]+)\s*[;{]", re.MULTILINE)


def php_file_name(rel_path: str, namespace: str | None) -> str | None:
    """The dotted class name a file that declares a namespace is found by, `{namespace}.{stem}` — what a
    `use` of that class resolves to; None for a file in the global namespace, which no `use` names."""
    if not namespace:
        return None
    return f"{namespace}\\{rel_path.rsplit('/', 1)[-1].removesuffix('.php')}".replace("\\", ".")


def php_file_namespace(source: str) -> str | None:
    """The first namespace the file declares, `namespace X;` or `namespace X { }`; None for none."""
    match = _NAMESPACE_RE.search(source)
    return match.group(1).strip("\\") if match else None
