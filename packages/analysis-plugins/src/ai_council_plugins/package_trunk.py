"""The package trunk — the prefix a project's own packages hang from.

## What it does not do

It does not know which packages are test code: the caller passes production packages only (the
write path's rule is `ai_council_shared.testness.is_test_node`). It does not see vendored code as
such either — a top-level root holding under a tenth of the packages is simply not given a trunk,
and whatever lives under it belongs to no trunk. And the 90 % rule is a shape, not a proof: a
project whose own code genuinely splits 85/15 below one prefix stops above the split.

## What it does

Descending from the top, it follows a child while that child holds at least 90 % of the packages
below the current node, and stops where no child does: `org` → `org.keycloak` (Keycloak), `org` →
… → `org.springframework.samples.petclinic` (petclinic), `src` → `src.bookshop`. A node that is
itself a package does not count against its children — Java writes every prefix (`org`,
`org.springframework`) as an empty package node, and counting those would stop the descent at
`org` on a project whose code is four levels below it.

When no top-level root dominates, each root holding at least a tenth of the packages gets its own
trunk (`auth` and `billing` side by side).

Why it exists (2026-09-23, Keycloak): L4 took the shallowest package as the root, ties broken by
iteration order, and got `com` — the parent of a test provider — over `org`, the parent of 1 100
production packages. L7 named every subsystem by its members' first segment, `org` … `org-10`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING

from ai_council_shared.testness import is_test_node

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisResult

#: A child holding at least this share of the packages below its parent is the way down.
TRUNK_DOMINANCE = 0.9

#: A top-level root holding less than this share of all packages gets no trunk of its own.
TRUNK_MIN_SHARE = 0.1


def package_trunks(
    dotted_names: Iterable[str],
    *,
    dominance: float = TRUNK_DOMINANCE,
    min_share: float = TRUNK_MIN_SHARE,
) -> list[str]:
    """The trunk(s) of the given production packages, largest root first."""
    names = {name for name in dotted_names if name}
    if not names:
        return []
    size: Counter[str] = Counter()
    children: dict[str, set[str]] = {}
    for name in names:
        parts = name.split(".")
        for depth in range(1, len(parts) + 1):
            prefix = ".".join(parts[:depth])
            size[prefix] += 1
            children.setdefault(".".join(parts[: depth - 1]), set()).add(prefix)

    def below(node: str) -> int:
        if not node:
            return len(names)
        return size[node] - (1 if node in names else 0)

    def descend(node: str) -> str:
        while True:
            best = max(children.get(node, ()), key=lambda child: (size[child], child), default=None)
            if best is None or size[best] < dominance * below(node):
                return node
            node = best

    top = descend("")
    if top:
        return [top]
    roots = sorted(children.get("", ()), key=lambda root: (-size[root], root))
    return [descend(root) for root in roots if size[root] >= min_share * len(names)]


def split_at_trunk(dotted: str, trunks: Sequence[str]) -> tuple[str | None, list[str]]:
    """(the trunk `dotted` belongs to, its segments below that trunk).

    An ancestor of a trunk sits at the trunk's own level (`org` for `org.keycloak`): it is one of
    the empty prefix packages, not foreign code. A package under no trunk comes back with its
    whole path and no trunk.
    """
    for trunk in sorted(trunks, key=len, reverse=True):
        if dotted == trunk or trunk.startswith(dotted + "."):
            return trunk, []
        if dotted.startswith(trunk + "."):
            return trunk, dotted[len(trunk) + 1:].split(".")
    return None, dotted.split(".")


def which_are_test_code(fqns: Iterable[str], *layers: AnalysisResult | None) -> set[str]:
    """The FQNs among `fqns` that are test code, by the rule the write path marks the graph by.

    `ai_council_shared.testness.is_test_node` over what each layer's node says about the FQN: a
    mark on any of them counts, and an FQN no layer describes is judged by its path and FQN
    alone. One reading of "test code" for every layer that judges production code in memory — a
    second copy would call a package production in a score and test code in the graph.
    """
    said: dict[str, list[dict[str, object]]] = {}
    wanted = set(fqns)
    for layer in layers:
        for node in layer.nodes if layer else []:
            if node.fqn in wanted:
                said.setdefault(node.fqn, []).append(node.properties)
    return {
        fqn for fqn in wanted
        if any(is_test_node(fqn, properties) for properties in said.get(fqn) or [{}])
    }
