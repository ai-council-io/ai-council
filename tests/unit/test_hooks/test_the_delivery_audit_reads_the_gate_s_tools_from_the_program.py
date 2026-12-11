"""The delivery audit counts knowledge-base calls by the gate's own list of tools.

The gate is the hook program now (`council-hooks kb-gate`, HK-3.2), and its list is one constant,
`KB_TOOLS` in `council-hooks/src/hooks/kb_gate.rs`. The audit read it out of `kb-gate.sh` before,
and once that file became a stub it fell back, silently, to the list it carried when it was
written: equal today, and blind to the next tool the gate learns.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "scripts/internal/delivery_audit.py"


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("delivery_audit_gate_tools", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _checkout(root: Path, constant: str) -> str:
    """A checkout holding only the gate's source with ``constant``."""
    source = root / "council-hooks/src/hooks/kb_gate.rs"
    source.parent.mkdir(parents=True)
    source.write_text(f"// the gate\n{constant}\n\npub fn run() {{}}\n", encoding="utf-8")
    return str(root)


def test_the_audit_reads_the_list_the_program_carries(tmp_path: Path) -> None:
    """A tool only the program's constant names must be counted: the fallback does not have it.

    The constant is written the way `kb_gate.rs` writes its own, one name per line."""
    checkout = _checkout(
        tmp_path,
        'pub(super) const KB_TOOLS: [&str; 2] = [\n    "list_knowledge",\n    "new_kb_tool",\n];',
    )
    assert _module().kb_tools(checkout) == frozenset({"list_knowledge", "new_kb_tool"})


def test_without_a_checkout_the_audit_keeps_its_own_list(tmp_path: Path) -> None:
    """A host that has this file alone still counts by the list the gate carried."""
    assert "brief_me_on" in _module().kb_tools(str(tmp_path))
