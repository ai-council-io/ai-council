"""Every config key a hook reads is declared in the packaged config.json.

`hook_config_value '.key' 'default'` returns the default silently when the key is absent, so
a key that a hook reads and the package never declares is a setting nobody can discover:
it is not in the file an operator opens, and — until 2026-09-14 — it was also not in the
whitelist the updater used to carry user edits across an install, so setting it by hand was
undone by the next self-update. `curate_debounce_minutes` lived exactly there for months;
the four `recall_*` keys were carried by the whitelist but never declared.

The population is derived from the hooks, not listed: a new `hook_config_value` call in a script,
or a new `config.value("<key>", …)` in the hook program (`council_hooks::config::Config::value`),
is in scope the moment it is written.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HOOKS = ROOT / "scripts" / "hooks"
PROGRAM = ROOT / "council-hooks" / "src"
CONFIG = HOOKS / "ai-council-conventions" / "config.json"

_READ = re.compile(r"hook_config_value\s+'\.([a-z_]+)'")
_READ_RUST = re.compile(r'\.value\(\s*"([a-z_]+)"')


def _keys_read_by_hooks() -> dict[str, list[str]]:
    sites: dict[str, list[str]] = {}
    for script in sorted(HOOKS.rglob("*.sh")):
        for n, line in enumerate(script.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for key in _READ.findall(line):
                sites.setdefault(key, []).append(f"{script.relative_to(ROOT)}:{n}")
    for source in sorted(PROGRAM.rglob("*.rs")):
        for n, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith("//"):
                continue
            for key in _READ_RUST.findall(line):
                sites.setdefault(key, []).append(f"{source.relative_to(ROOT)}:{n}")
    return sites


def test_the_population_is_not_empty() -> None:
    """Anti-vacuity: a regex that has drifted from the call shape finds nothing and passes."""
    assert len(_keys_read_by_hooks()) >= 5


def test_every_key_a_hook_reads_is_declared() -> None:
    declared = set(json.loads(CONFIG.read_text(encoding="utf-8")))
    undeclared = {k: v for k, v in _keys_read_by_hooks().items() if k not in declared}
    assert not undeclared, (
        "hooks read config keys that config.json does not declare — an operator cannot "
        "find them and the updater cannot tell a user edit from an upstream default:\n"
        + "\n".join(f"  {k}: {', '.join(v)}" for k, v in sorted(undeclared.items()))
    )
