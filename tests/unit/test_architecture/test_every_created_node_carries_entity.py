"""Every node the product's Cypher creates carries `:Entity` from the moment it is written.

WHAT THIS DOES NOT DO, first. It reads string literals — plain strings, `str.format` templates
and whole f-strings — for `MERGE (x:Label …` and `CREATE (x:Label …`, and asks whether the same
text gives `x` the label, in the pattern (`:Label:Entity`) or by a `SET x:Entity`. It does not
see a node created at the far end of a relationship pattern (`MERGE (a)-[:R]->(b:Label)`), a
label arriving as a parameter, or a query assembled from pieces none of which holds the whole
statement. Those shapes create no node in this tree today; a new one would pass unseen.

## Why

Reads of one project start from the `Entity(project_id)` index (ADR-117), and so does the
bounded purge of a deleted or cleared project (ADR-180): a node without `:Entity` is invisible
to both. graph-service's startup labels every node that lacks it
(`MATCH (n) WHERE NOT n:Entity SET n:Entity`, `Neo4jRepository._ensure_indexes`), so the gap
lasts from the write until the next restart — which on a stand that restarts rarely is most of
the time. Measured 2026-09-28 on the local stand, read-only:

    MATCH (n) WHERE NOT n:Entity RETURN labels(n), count(*)
      -> ["BranchInference"] 46, ["BranchSweepState"] 2

Four writers created such nodes: the branch-inference cache (`:BranchInference`,
`:BranchSweepState`), decision options (`:Option`) and review dismissals (`:ReviewDismissal`).
Each now labels the node in the statement that creates it.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]

#: `MERGE (x:A:B …` / `CREATE (x:{label} …` — the variable and the label chain written on it.
_CREATION = re.compile(r"\b(?:MERGE|CREATE)\s*\(\s*(\w+)\s*((?::\s*(?:\w+|\{[^}]*\}))+)")
_CYPHER_COMMENT = re.compile(r"//[^\n]*")


def _sources() -> list[Path]:
    roots = [*(_ROOT / "services").glob("*/src"), *(_ROOT / "packages").glob("*/src")]
    return sorted(
        path
        for root in roots
        for path in root.rglob("*.py")
        if "node_modules" not in path.parts and "ai_council_proto" not in path.parts
    )


def _is_text(node: ast.AST) -> bool:
    return isinstance(node, ast.JoinedStr) or (isinstance(node, ast.Constant) and isinstance(node.value, str))


def _render(node: ast.AST) -> str:
    """A string as a statement would carry it, with `{…}` where a value goes."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(_render(part) if _is_text(part) else "{…}" for part in node.values)
    return "{…}"


def _splice(node: ast.AST) -> list[ast.AST]:
    """The operands of a `a + b + c` chain, left to right; the node itself when it is no chain."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return [*_splice(node.left), *_splice(node.right)]
    return [node]


def _texts(tree: ast.AST) -> list[tuple[int, str]]:
    """Every string a statement could be sent as: constants, each f-string WHOLE, and each `+`
    chain that joins a string WHOLE.

    An f-string is read as one text with `{…}` where a value goes, and so is a statement spliced
    from literals with `+` (`branches.UPSERT_BRANCHES`): its creation clause and its `SET x:Entity`
    can sit in different literal parts. A string standing alone as a statement — a docstring above
    all — is left out: Python discards its value, so no driver can receive it, and the prose
    describing a creation clause is exactly such a string.
    """
    discarded = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, (ast.Constant, ast.JoinedStr))
    }
    read_whole = {id(part) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for part in node.values}
    texts: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if id(node) in discarded or id(node) in read_whole or not isinstance(node, ast.expr):
            continue
        operands = _splice(node)
        if len(operands) > 1 and any(_is_text(part) for part in operands):
            read_whole.update(id(sub) for sub in ast.walk(node) if sub is not node)
            texts.append((node.lineno, "".join(_render(part) for part in operands)))
        elif _is_text(node):
            texts.append((node.lineno, _render(node)))
    return texts


def _unlabelled_creations(text: str) -> list[str]:
    """Each `var:Label` this text creates without also giving `var` the `:Entity` label."""
    cypher = _CYPHER_COMMENT.sub("", text)
    missing: list[str] = []
    for match in _CREATION.finditer(cypher):
        var, chain = match.group(1), match.group(2)
        if re.search(r":\s*Entity\b", chain):
            continue
        if re.search(rf"\b{re.escape(var)}\s*:\s*Entity\b", cypher):
            continue
        missing.append(f"{var}{chain.replace(' ', '')}")
    return missing


def _violations() -> tuple[list[str], int]:
    found: list[str] = []
    creations = 0
    for path in _sources():
        for line, text in _texts(ast.parse(path.read_text(), filename=str(path))):
            creations += len(_CREATION.findall(_CYPHER_COMMENT.sub("", text)))
            for node in _unlabelled_creations(text):
                found.append(f"{path.relative_to(_ROOT)}:{line}: creates ({node}) without :Entity")
    return found, creations


def test_the_instrument_tells_a_labelled_creation_from_an_unlabelled_one() -> None:
    # Known answers, both directions, through the same function the sweep uses.
    assert _unlabelled_creations("MERGE (r:BranchInference {fqn: row.fqn}) SET r += row.props") == [
        "r:BranchInference",
    ]
    assert _unlabelled_creations("CREATE (a:ClaimReviewProbe:Entity) SET a = $props") == []
    assert (
        _unlabelled_creations(
            "MERGE (n:{label} {{fqn: node.fqn}}) SET n += node.properties SET n:Entity{marker_clause}",
        )
        == []
    )
    assert (
        _unlabelled_creations(
            "// MERGE (x:Ghost) in a comment is prose\nMATCH (n:Entity) RETURN n",
        )
        == []
    )
    # A relationship MERGE between existing nodes creates no node.
    assert _unlabelled_creations("MERGE (a)-[r:DEPENDS_ON]->(b) SET r += $props") == []


def _violations_in(source: str) -> list[str]:
    return [node for _, text in _texts(ast.parse(source)) for node in _unlabelled_creations(text)]


def test_a_statement_spliced_with_plus_is_read_whole() -> None:
    # `branches.UPSERT_BRANCHES` splices fragments in with `+`: its MERGE sits in the first literal
    # and its `SET b:Entity` in the last. Read part by part, the labelled creation looks unlabelled.
    labelled = 'Q = """MERGE (b:Branch {fqn: row.fqn})\n""" + PIECE + mark("b") + """\nSET b:Entity\n"""'
    unlabelled = 'Q = """MERGE (b:Branch {fqn: row.fqn})\n""" + PIECE + """\nSET b.seen = 1\n"""'
    assert _violations_in(labelled) == []
    assert _violations_in(unlabelled) == ["b:Branch"]
    # A `+` that joins no string is not a statement, and a text spliced into one is read once.
    assert _violations_in("n = a + b") == []
    assert _violations_in('Q = "MERGE (x:Ghost) " + PIECE') == ["x:Ghost"]


def test_every_created_node_carries_entity() -> None:
    violations, creations = _violations()
    # Control: the sweep must see the creators it is about — the batch writer alone is dozens of
    # labels, and branches, curator actions and verdicts write their own. An empty population
    # would pass for any tree.
    assert creations >= 10, f"the sweep found only {creations} creation clause(s) — it is blind"
    assert not violations, (
        "a node created without :Entity is invisible to every project read (ADR-117) and to the "
        "bounded purge (ADR-180) until graph-service next restarts — give it the label in the "
        "statement that creates it (`SET x:Entity`):\n    " + "\n    ".join(violations)
    )
