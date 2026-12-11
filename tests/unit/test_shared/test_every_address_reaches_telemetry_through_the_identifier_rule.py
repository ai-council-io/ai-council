"""Every road an address takes into a telemetry event goes through the identifier rule (KR-53, decided 3).

The rule (`ai_council_shared.telemetry.identifiers`) refuses a branch name, a code-entity FQN with or
without the project prefix, and hashes the tail of what it keeps. It is worth nothing on a road that does
not call it, so this gate finds the roads from the source tree rather than from a list:

* **the messages** — the telemetry ingest messages whose field carries addresses: every message of
  `ai_council.telemetry.v1` with a `delivered_knowledge` field (an MCP answer's deliveries), and
  `RecordClientHookEventRequest`, whose `payload` carries the identifier keys the hook vocabulary declares
  (`HookEvent.identifier_keys`);
* **the writers** — every construction of such a message, in every production package (`services/*/src`,
  `packages/*/src`, read where the interpreter imports them from), that passes the address field;
* **the requirement** — the module that builds it calls `safe_identifier` or `safe_identifiers_from_rendered`,
  itself or through a function it imports from another production module that does (to any depth).

A construction that passes no address field (the session-boundary event) is not a writer, and is printed as
such rather than skipped in silence.

## What this gate cannot see

It judges a MODULE, not the value: a module that sanitises one address and builds an event from another
passes. It sees constructions by the message's class name, so a message built through `getattr` or a factory
taking the class as an argument is invisible. A new address-carrying field on another message is outside the
population until it is named in `_ADDRESS_FIELDS`. Where the rule is applied is pinned per road elsewhere:
the client payload by `tests/unit/test_hook_event_contract/test_every_client_payload_key_is_classified.py`
and `tests/unit/api_gateway/test_a_raw_fqn_from_a_client_never_reaches_telemetry.py`, the MCP harvest by
`tests/unit/test_mcp_server/test_an_mcp_read_records_what_it_handed_over_whole.py`.

WHAT TURNS IT RED: a production module building `McpToolCallEvent(delivered_knowledge=...)` or
`RecordClientHookEventRequest(payload=...)` that reaches neither function (seen red on a copy of the tree
with the harvest removed from `mcp_middleware`, and on a planted writer below); a named field that no longer
exists on its message.
"""

from __future__ import annotations

import ast
import dataclasses
import importlib.util
from dataclasses import dataclass
from pathlib import Path

import pytest
from ai_council_proto.ai_council.telemetry import v1 as telemetry_v1
from ai_council_shared.hook_events import HookEvent

REPO = Path(__file__).resolve().parents[3]

#: The functions that ARE the identifier rule.
_RULE = frozenset({"safe_identifier", "safe_identifiers_from_rendered"})

#: The fields that carry addresses into telemetry. `delivered_knowledge` is looked up on every message of the
#: telemetry package; the hook payload is one message's map, keyed by the vocabulary.
_DELIVERED_FIELD = "delivered_knowledge"
_HOOK_PAYLOAD = ("RecordClientHookEventRequest", "payload")


def _address_fields() -> dict[str, str]:
    """Message class name -> the keyword that carries addresses into it."""
    out: dict[str, str] = {}
    for name, value in vars(telemetry_v1).items():
        if (
            isinstance(value, type)
            and dataclasses.is_dataclass(value)
            and _DELIVERED_FIELD in {field.name for field in dataclasses.fields(value)}
        ):
            out[name] = _DELIVERED_FIELD
    message, field = _HOOK_PAYLOAD
    out[message] = field
    return out


def _production_roots() -> list[Path]:
    """Each production package's directory as the interpreter imports it (a copy on PYTHONPATH wins)."""
    roots: list[Path] = []
    for src in sorted([*REPO.glob("services/*/src"), *REPO.glob("packages/*/src")]):
        if src.parent.name == "proto-gen":
            continue
        for package in sorted(p for p in src.iterdir() if (p / "__init__.py").is_file()):
            spec = importlib.util.find_spec(package.name)
            located = spec.submodule_search_locations if spec is not None else None
            roots.append(Path(next(iter(located))) if located else package)
    return roots


@dataclass(frozen=True)
class Site:
    path: Path
    line: int
    message: str
    carries_address: bool


class _Tree:
    """The production modules, parsed once, addressable by dotted name."""

    def __init__(self, package_dirs: list[Path]) -> None:
        self._modules: dict[str, Path] = {}
        for package in package_dirs:
            for path in package.rglob("*.py"):
                relative = path.relative_to(package.parent).with_suffix("")
                parts = relative.parts[:-1] if relative.name == "__init__" else relative.parts
                self._modules[".".join(parts)] = path
        self._parsed: dict[Path, ast.Module] = {}

    def paths(self) -> list[Path]:
        return sorted(self._modules.values())

    def parse(self, path: Path) -> ast.Module:
        if path not in self._parsed:
            self._parsed[path] = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        return self._parsed[path]

    def module(self, dotted: str) -> Path | None:
        return self._modules.get(dotted)

    def reaches_the_rule(
        self, path: Path, names: set[str] | None = None, seen: set[tuple[Path, str]] | None = None,
    ) -> bool:
        """Whether the module (or, given `names`, those functions of it) calls the rule, here or through imports."""
        seen = set() if seen is None else seen
        tree = self.parse(path)
        bodies = _bodies(tree, names)
        called = {name for body in bodies for name in _called_names(body)}
        if called & _RULE:
            return True
        local = {node.name for node in tree.body if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)}
        for name in sorted(called & local):
            if (path, name) not in seen:
                seen.add((path, name))
                if self.reaches_the_rule(path, {name}, seen):
                    return True
        for source, name in _imported_functions(tree):
            target = self.module(source)
            if target is None or name not in called or (target, name) in seen:
                continue
            seen.add((target, name))
            if self.reaches_the_rule(target, {name}, seen):
                return True
        return False


def _bodies(tree: ast.Module, names: set[str] | None) -> list[ast.AST]:
    if names is None:
        return [tree]
    return [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name in names
    ]


def _called_names(node: ast.AST) -> set[str]:
    out: set[str] = set()
    for call in ast.walk(node):
        if isinstance(call, ast.Call):
            if isinstance(call.func, ast.Name):
                out.add(call.func.id)
            elif isinstance(call.func, ast.Attribute):
                out.add(call.func.attr)
    return out


def _imported_functions(tree: ast.Module) -> list[tuple[str, str]]:
    return [
        (node.module, alias.name)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
        for alias in node.names
    ]


def _sites(tree: _Tree, fields: dict[str, str]) -> list[Site]:
    sites: list[Site] = []
    for path in tree.paths():
        for node in ast.walk(tree.parse(path)):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            if name in fields:
                keywords = {keyword.arg for keyword in node.keywords}
                sites.append(Site(path, node.lineno, name, fields[name] in keywords))
    return sites


def _unsanitised(tree: _Tree, fields: dict[str, str]) -> list[Site]:
    return [site for site in _sites(tree, fields) if site.carries_address and not tree.reaches_the_rule(site.path)]


def test_the_address_fields_exist_and_the_hook_payload_carries_identifiers() -> None:
    fields = _address_fields()
    assert any(field == _DELIVERED_FIELD for field in fields.values()), (
        "no telemetry message carries deliveries any more"
    )
    message, field = _HOOK_PAYLOAD
    assert field in {f.name for f in dataclasses.fields(getattr(telemetry_v1, message))}
    assert any(event.identifier_keys for event in HookEvent), "the hook vocabulary declares no identifier keys"


def test_every_production_writer_of_an_address_reaches_the_identifier_rule() -> None:
    fields = _address_fields()
    tree = _Tree(_production_roots())
    sites = _sites(tree, fields)
    writers = [site for site in sites if site.carries_address]
    print("\n".join(
        f"{'writer' if s.carries_address else 'no address'}: "
        f"{s.path.relative_to(s.path.parents[3])}:{s.line} {s.message}"
        for s in sites
    ))
    # Known answers, not the population: the MCP harvest and the gateway's two hook events are writers, and
    # the session-boundary event carries no address. A gate that found none of them would be blind, not green.
    found = {(s.path.name, s.message, s.carries_address) for s in sites}
    assert ("mcp_middleware.py", "McpToolCallEvent", True) in found
    assert ("telemetry.py", "RecordClientHookEventRequest", True) in found
    assert ("conventions.py", "RecordClientHookEventRequest", True) in found
    assert ("wrap.py", "McpToolCallEvent", False) in found
    assert writers
    bad = [site for site in writers if not tree.reaches_the_rule(site.path)]
    assert not bad, "an address reaches telemetry without the identifier rule: " + ", ".join(
        f"{site.path}:{site.line} {site.message}" for site in bad
    )


@pytest.mark.parametrize(
    ("body", "unsanitised"),
    [
        # The planted writer: an address straight into the event.
        ("def emit(x):\n    return McpToolCallEvent(delivered_knowledge=[x])\n", True),
        # Through the rule in the same module.
        (
            "from ai_council_shared.telemetry.identifiers import safe_identifier\n"
            "def emit(x):\n    return McpToolCallEvent(delivered_knowledge=[safe_identifier(x)])\n",
            False,
        ),
        # Through a function of another production module that calls the rule.
        (
            "from pkg.helper import clean\ndef emit(p):\n"
            "    return RecordClientHookEventRequest(payload=clean(p))\n",
            False,
        ),
        # Importing that module is not enough: the function that reaches the rule must be called.
        ("from pkg.helper import clean\ndef emit(p):\n    return RecordClientHookEventRequest(payload=p)\n", True),
        # No address field: not a writer.
        ("def emit():\n    return McpToolCallEvent(tool_name='__boundary__')\n", False),
    ],
)
def test_the_gate_on_a_tree_whose_answer_is_known(tmp_path: Path, body: str, unsanitised: bool) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (package / "helper.py").write_text(
        "from ai_council_shared.telemetry.identifiers import safe_identifier\n"
        "def clean(p):\n    return {k: safe_identifier(v) for k, v in p.items()}\n",
    )
    (package / "writer.py").write_text(body)
    found = _unsanitised(_Tree([package]), _address_fields())
    assert bool(found) is unsanitised, found
