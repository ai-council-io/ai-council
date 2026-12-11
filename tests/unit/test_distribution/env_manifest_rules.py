"""How the env manifest is held against compose files — one copy of each rule for every build.

``infrastructure/env-manifest.json`` names the variables a deploy needs in ``.env`` and how each
is obtained; ``scripts/env_reconcile.py`` reads it before a deploy writes anything. A registry
nobody is forced to update is a latent defect (convention: correctness must not depend on a
hand-maintained registry), and this one guards the class that has broken production before: a
release introduces a variable no deploy path writes. So every rule here takes the compose files
and the manifest entries from its caller and derives its expectation from them: the open tree
passes its own compose files and manifest, a build that ships more passes its whole set.

What these rules do NOT catch: a variable only a service reads (pydantic-settings, no compose
reference) — the compose files cannot say whose it is. A database password for a store
bootstrap.sh never touches is not named there, so the bootstrap relation says nothing about it.
A nested reference (``${A:-${HOME}/x}``) never makes its inner variable required: it is consulted
only while the outer one is unset, so it belongs to the outer variable's default.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Iterable, Iterator, Sequence
from functools import cache
from pathlib import Path
from types import ModuleType

from tests.compose_yaml import load_compose_text

REPO = Path(__file__).resolve().parents[3]
TOOL = REPO / "scripts" / "env_reconcile.py"
OPEN_MANIFEST = REPO / "infrastructure" / "env-manifest.json"
BOOTSTRAP = REPO / "infrastructure" / "postgres" / "bootstrap.sh"
OPEN_TEMPLATE = REPO / "infrastructure" / ".env.example"

NO_DEFAULT = ("", "?", ":?")
WITH_DEFAULT = ("-", ":-")


@cache
def tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("env_reconcile", TOOL)
    assert spec is not None and spec.loader is not None, f"cannot load {TOOL}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def manifest_variables(path: Path) -> list[dict]:
    return json.loads(path.read_text("utf-8"))["variables"]


def references(path: Path) -> list:
    return tool().compose_references(path.read_text("utf-8"))


def _yaml_strings(node: object) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from _yaml_strings(key)
            yield from _yaml_strings(value)
    elif isinstance(node, list):
        for item in node:
            yield from _yaml_strings(item)


def scanner_disagreement(path: Path) -> str:
    """Empty when the tool's line scanner finds what a YAML parser leaves for compose to interpolate.

    The tool cannot import PyYAML (stdlib only, hosts may lack it), so it finds YAML comments and
    block scalars line by line.
    """
    text = path.read_text("utf-8")
    by_lines = {(r.name, r.modifier, r.nested) for r in tool().compose_references(text)}
    by_parser = {
        (r.name, r.modifier, r.nested)
        for string in _yaml_strings(load_compose_text(text))
        for r in tool().references_in_scalar(string)
    }
    if by_lines == by_parser:
        return ""
    return (
        f"{path.name}: line scanner and YAML parser disagree\n"
        f"  only by lines:  {sorted(by_lines - by_parser)}\n"
        f"  only by parser: {sorted(by_parser - by_lines)}"
    )


def required_without_default(compose_files: Iterable[Path]) -> dict[str, set[str]]:
    """Every ``${VAR}`` with no default -> the files that read it."""
    population: dict[str, set[str]] = {}
    for path in compose_files:
        for reference in references(path):
            if not reference.nested and reference.modifier in NO_DEFAULT:
                population.setdefault(reference.name, set()).add(path.name)
    return population


def undeclared_variables(population: dict[str, set[str]], variables: Sequence[dict]) -> list[str]:
    declared = {v["name"] for v in variables if v["kind"] in ("secret", "required")}
    return [f"{name} ({', '.join(sorted(population[name]))})" for name in sorted(set(population) - declared)]


def stale_guard_volumes(compose_files: Iterable[Path], variables: Sequence[dict]) -> dict[str, str]:
    """Guard volumes no given compose file declares — the tool would generate a secret for a store that exists."""
    declared: set[str] = set()
    for path in compose_files:
        declared |= set((load_compose_text(path.read_text("utf-8")) or {}).get("volumes") or {})
    guards = {v["name"]: v["guard_volume"] for v in variables if v.get("guard_volume")}
    assert guards, "no entry has a guard volume — this check is vacuous"
    return {name: volume for name, volume in guards.items() if volume not in declared}


def replace_default_problems(compose_files: Sequence[Path], variables: Sequence[dict]) -> list[str]:
    """A ``replace_default`` entry needs a compose default at every use, or an existing store stops the deploy."""
    uses: dict[str, list[tuple[str, str]]] = {v["name"]: [] for v in variables if v.get("replace_default")}
    assert uses, "no replace_default entry — this check is vacuous"
    for path in compose_files:
        for reference in references(path):
            if reference.name in uses:
                uses[reference.name].append((path.name, reference.modifier))
    problems: list[str] = []
    for name, found in uses.items():
        if not found:
            problems.append(f"{name} is marked replace_default but no compose file given uses it")
        bare = [f"{file} ({modifier or 'no modifier'})" for file, modifier in found if modifier not in WITH_DEFAULT]
        if bare:
            problems.append(f"{name} is marked replace_default, but these references have no default to keep: {bare}")
    return problems


def _unconditional_bootstrap_lines(text: str) -> list[str]:
    lines: list[str] = []
    in_do_block = False
    for line in text.splitlines():
        stripped = line.strip()
        if re.match(r"DO\s+\\?\$\\?\$", stripped):
            in_do_block = True
        elif re.match(r"\\?\$\\?\$\s*;", stripped):
            in_do_block = False
        elif not in_do_block and not stripped.startswith(("#", "--")):
            lines.append(stripped)
    return lines


def unapplied_bootstrap_passwords(bootstrap_text: str, variables: Sequence[dict]) -> list[str]:
    """Unguarded secrets bootstrap.sh names but does not re-apply with an unconditional ``ALTER ROLE``.

    postgres-bootstrap signs in as the superuser and re-applies each role password it manages, and
    every consumer of those roles waits for it, so only that statement makes a new password safe
    for an existing store. A secret bootstrap merely MENTIONS (POSTGRES_PASSWORD, which it signs
    in with) must keep its guard volume. A statement inside a ``DO $$ ... $$`` block runs only when
    the role is created, so it does not count.
    """
    subjects = [
        v["name"]
        for v in variables
        if v["kind"] == "secret"
        and not v.get("guard_volume")
        and re.search(rf"\b{re.escape(v['name'])}\b", bootstrap_text)
    ]
    assert subjects, "no unguarded secret is named in bootstrap.sh — this check is vacuous"
    lines = _unconditional_bootstrap_lines(bootstrap_text)
    unapplied: list[str] = []
    for name in subjects:
        statement = re.compile(rf"ALTER ROLE\s+\w+\s+WITH LOGIN PASSWORD\s+'\$\{{{re.escape(name)}\}}'\s*;")
        if not any(statement.fullmatch(line) for line in lines):
            unapplied.append(name)
    return unapplied


def template_gaps(template: Path, variables: Sequence[dict]) -> list[str]:
    """Entries a template does not name as a line the writer fills in place (``NAME=`` or ``# NAME=``).

    An obsolete entry must appear only commented out: a template must not tell anyone to set it.
    """
    text = template.read_text("utf-8")
    gaps: list[str] = []
    for variable in variables:
        name = re.escape(variable["name"])
        active = re.search(rf"^[ \t]*(?:export[ \t]+)?{name}=", text, re.M)
        commented = re.search(rf"^#[ ]?(?:export[ \t]+)?{name}=", text, re.M)
        if variable["kind"] == "obsolete":
            if active or not commented:
                gaps.append(f"obsolete {variable['name']} must appear only commented out")
        elif not (active or commented):
            gaps.append(f"does not name {variable['name']}")
    return gaps


def unknown_generators(variables: Sequence[dict]) -> list[str]:
    named = {v["generator"] for v in variables if "generator" in v}
    assert named, "no generator named — this check is vacuous"
    return sorted(named - set(tool().GENERATORS))
