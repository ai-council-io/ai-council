"""Which dependency cycles L8 reports does not depend on the order Python happens to hash strings.

`_find_cycles` walked a dict of SETS depth-first and recorded a cycle at every back edge. The
order a set of strings iterates in changes with `PYTHONHASHSEED`, which is random per process, so
two analyses of the same code met the packages in different orders and reported different cycles.
Measured on Keycloak, 2026-09-24, same code and data: 219 cyclic_dependency findings under one
seed, 201 under another — the 200 → 216 → 196 the demo numbers moved through between runs, and
L9's `cycle_count` with them.

Each seed runs in its own interpreter, because a seed only takes effect at start-up.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

_PROBE = """
import json
from ai_council_plugins.l8_smells.common import _find_cycles
adj = {
    "a": {"b"}, "b": {"c", "d"}, "c": {"a", "d"}, "d": {"a", "e"}, "e": {"b", "f"},
    "f": {"g"}, "g": {"e", "h"}, "h": {"f", "i"}, "i": {"j"}, "j": {"h", "k"}, "k": {"i", "a"},
}
print(json.dumps(sorted("->".join(sorted(c)) for c in _find_cycles(adj))))
"""


def _cycles_under(seed: int) -> list[str]:
    run = subprocess.run(
        [sys.executable, "-c", _PROBE], capture_output=True, text=True, check=True,
        env={**os.environ, "PYTHONHASHSEED": str(seed)},
    )
    return json.loads(run.stdout)


def test_the_same_graph_yields_the_same_cycles_under_every_hash_seed() -> None:
    answers = {tuple(_cycles_under(seed)) for seed in range(8)}

    assert len(answers) == 1, f"{len(answers)} different answers for one graph: {sorted(answers)}"
    assert next(iter(answers)), "the fixture has cycles, so an empty answer is a broken finder"
