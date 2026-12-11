#!/usr/bin/env python3
"""Render the MCP tool registry into the AUTOGEN blocks of skills and docs.

Why this exists
---------------
A skill is the one document the model reads INSTEAD of the code, so a stale
skill does not produce a stale sentence — it produces an agent calling a tool
that no longer exists. The ai-council skill kept an "LLM synthesis (L11)"
section advertising ``get_summaries`` / ``get_process_flows`` long after L11 was
deleted, and advertised "16 MCP tools" while 52 were registered. Neither drift
broke anything that anybody watched.

So the tool inventory is not written by hand any more. It is rendered from the
two sources that cannot lie: the **live FastMCP registry** (what the server
actually exposes) and ``mcp_tool_profiles.yml`` (how those tools are
classified). ``--check`` prints ``DRIFT:`` and exits non-zero;
``tests/unit/test_skill_docs_drift.py`` runs the same code so the build breaks
before a human has to notice.

This is the option-2 shape of the project's "Correctness must not depend on a
hand-maintained registry" convention: the list stays, forgetting it is
impossible.

Governed files are DISCOVERED, not listed
-----------------------------------------
Any markdown file in the repo that contains an ``<!-- AUTOGEN:key START -->``
marker is governed — there is no table of target paths to keep in sync. Adding a
block anywhere opts that file in, including to the two whole-file checks
(ghost tool names, stale counts) that catch the drift blocks cannot.

Usage
-----
    uv run python scripts/gen_skill_sections.py            # rewrite in place
    uv run python scripts/gen_skill_sections.py --check    # CI gate
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

# Directory names never scanned. ``worktrees`` can hold a whole second checkout;
# governing a file inside one would fight with the checkout it came from.
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "build",
        "dist",
        "node_modules",
        # Cargo's build directory: council-hooks/target/tmp holds whole copies of older trees
        # (the hook parity instrument's references), whose SKILL.md is not this tree's.
        "target",
        "worktrees",
    },
)

_BLOCK_RE = re.compile(
    r"(?P<start><!-- AUTOGEN:(?P<key>[A-Za-z0-9_-]+) START[^>]*-->\n)"
    r"(?P<body>.*?)"
    r"(?P<end><!-- AUTOGEN:(?P=key) END -->)",
    re.DOTALL,
)

# A stale count in prose ages every time a tool ships, so the generator owns it.
_COUNT_RE = re.compile(r"\b(\d+)(?P<tail> MCP tools)\b")

# Backtick spans, so the ghost check reads `get_summaries` and
# `get_summaries(level=4)` alike but never touches a fenced code block.
_TICKED_RE = re.compile(r"`([^`\n]+)`")
_LEADING_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*")


# ---------------------------------------------------------------------------
# The live registry
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ToolFact:
    """One tool, as the server and the YAML jointly describe it."""

    name: str
    module: str
    summary: str
    markers: tuple[str, ...]
    profiles: tuple[str, ...]
    params: tuple[str, ...]


@dataclass(frozen=True)
class Registry:
    """Everything the blocks are rendered from."""

    tools: tuple[ToolFact, ...]
    markers: tuple[tuple[str, str], ...]
    profiles: tuple[dict[str, str], ...]
    contexts: tuple[dict[str, str], ...]
    modes: tuple[dict[str, str], ...]

    #: Names that WERE registered tools and are not now: what git's history knows, joined with
    #: the record that travels with the tree (`RETIRED_RECORD`), minus the live tools.
    retired: tuple[str, ...] = ()

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(t.name for t in self.tools)

    @property
    def param_names(self) -> frozenset[str]:
        return frozenset(p for t in self.tools for p in t.params)


def load_registry() -> Registry:
    """Introspect the real mcp-server in a subprocess.

    A subprocess, not an import, for two reasons that both bite in-process:
    importing ``mcp_server.server`` runs ``apply_profile()``, which DELETES the
    tools the active profile excludes — so an in-process read would silently
    document 46 of 52 tools — and the import would leave that mutated server
    behind for every other test in the session.
    """
    env = dict(os.environ)
    env["AI_COUNCIL_MCP_TOOL_PROFILE"] = "all"
    env.setdefault("AI_COUNCIL_API_TOKEN", "")
    env["AI_COUNCIL_TELEMETRY_ENABLED"] = "false"
    proc = subprocess.run(  # noqa: S603 - fixed argv, our own file
        [sys.executable, str(Path(__file__).resolve()), "--dump-registry"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        cwd=str(REPO_ROOT),
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"could not introspect the MCP registry (exit {proc.returncode}).\n"
            f"stderr:\n{proc.stderr[-4000:]}",
        )
    raw = json.loads(proc.stdout)
    return Registry(
        tools=tuple(
            ToolFact(
                name=t["name"],
                module=t["module"],
                summary=t["summary"],
                markers=tuple(t["markers"]),
                profiles=tuple(t["profiles"]),
                params=tuple(t["params"]),
            )
            for t in raw["tools"]
        ),
        markers=tuple((m["name"], m["description"]) for m in raw["markers"]),
        profiles=tuple(raw["profiles"]),
        contexts=tuple(raw["contexts"]),
        modes=tuple(raw["modes"]),
        retired=retired_tool_names([t["name"] for t in raw["tools"]], REPO_ROOT),
    )


def _dump_the_open_build() -> str:
    """`_dump_registry` with mcp-server's build extension kept out of this process.

    The skill documents the OPEN build: a module set to None in `sys.modules` is not found, so the
    server loads the contract itself and registers no extension tool. The inventory is then the same
    in the full tree and the open one (ADR-236, decision 10).
    """
    from ai_council_shared.extensions import extension_module_name

    sys.modules[extension_module_name("mcp_server")] = None  # type: ignore[assignment]
    return _dump_registry()


def _dump_registry() -> str:
    """Run inside the subprocess: import everything, serialise the truth."""
    import importlib
    import pkgutil

    import mcp_server.server as server_module
    import mcp_server.tools as tools_pkg
    import yaml
    from ai_council_shared._resources import resource_path
    from ai_council_shared.tools.profiles import load_profiles

    # Import EVERY tool module, discovered from the package — a hand-listed
    # subset would miss the next module, and misses one today: ``switch_mode``
    # is imported by ``main()``, not by ``server.py``.
    for found in pkgutil.iter_modules(tools_pkg.__path__):
        importlib.import_module(f"mcp_server.tools.{found.name}")

    profiles_path = resource_path("mcp_tool_profiles.yml")
    marker_registry = load_profiles(profiles_path)
    modes_raw = yaml.safe_load(resource_path("mcp_modes.yml").read_text(encoding="utf-8")) or {}

    live = server_module.mcp._tool_manager._tools  # noqa: SLF001 - no public accessor
    profile_names = sorted(marker_registry.profiles)
    membership = {name: marker_registry.resolve_tools_for_profile(name) for name in profile_names}

    tools = []
    for name in sorted(live):
        tool = live[name]
        properties = (tool.parameters or {}).get("properties", {})
        tools.append(
            {
                "name": name,
                "module": getattr(tool.fn, "__module__", "") or "",
                "summary": _summarise(tool.description or ""),
                "markers": sorted(m.value for m in marker_registry.get_markers(name)),
                "profiles": [p for p in profile_names if name in membership[p]],
                "params": sorted(properties),
            },
        )

    payload = {
        "tools": tools,
        "markers": [
            {"name": name, "description": marker_registry.marker_descriptions.get(name, "")}
            for name in sorted(marker_registry.marker_descriptions)
        ],
        "profiles": [
            {
                "name": name,
                "description": marker_registry.profiles[name].description,
                "include": sorted(m.value for m in marker_registry.profiles[name].include_markers),
                "exclude": sorted(m.value for m in marker_registry.profiles[name].exclude_markers),
            }
            for name in profile_names
        ],
        "contexts": [
            {
                "name": name,
                "description": str(cfg.get("description", "")),
                "default_profile": str(cfg.get("default_profile", "")),
            }
            for name, cfg in sorted((modes_raw.get("contexts") or {}).items())
        ],
        "modes": [
            {
                "name": name,
                "description": str(cfg.get("description", "")),
                "add": sorted(cfg.get("add_markers") or []),
                "remove": sorted(cfg.get("remove_markers") or []),
            }
            for name, cfg in sorted((modes_raw.get("modes") or {}).items())
        ],
    }
    return json.dumps(payload)


def _summarise(description: str, limit: int = 190) -> str:
    """First paragraph of a tool's docstring, trimmed at a sentence boundary."""
    paragraph = description.strip().split("\n\n", 1)[0]
    text = " ".join(paragraph.split())
    if len(text) <= limit:
        return text
    cut = text.rfind(". ", 0, limit)
    return (text[: cut + 1] if cut > 0 else text[:limit].rstrip() + "…").strip()


# ---------------------------------------------------------------------------
# Block rendering
# ---------------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _render_tool_inventory(reg: Registry) -> str:
    profile_names = [p["name"] for p in reg.profiles if p["name"] != "all"]
    lines = [
        "",
        f"AI Council registers **{len(reg.tools)} MCP tools**. This inventory is generated from the",
        "live server registry — if a tool is not in this table it does not exist, and if it is",
        "here you can call it. The *Profiles* column lists the profiles that expose the tool",
        f"(one of {', '.join(f'`{n}`' for n in profile_names)}); profile `all` exposes every tool",
        "and is therefore not repeated per row. An empty *Profiles* cell means the tool is only",
        "reachable under `all` — its function is guaranteed elsewhere (see the `HookDelivered`",
        "marker).",
        "",
    ]
    by_module: dict[str, list[ToolFact]] = {}
    for tool in reg.tools:
        by_module.setdefault(tool.module, []).append(tool)

    for module in sorted(by_module):
        lines += [
            f"#### `{module.rsplit('.', 1)[-1]}.py`",
            "",
            "| Tool | Markers | Profiles | When to call it |",
            "|---|---|---|---|",
        ]
        for tool in sorted(by_module[module], key=lambda t: t.name):
            profiles = " ".join(p for p in tool.profiles if p != "all") or "—"
            lines.append(
                f"| `{tool.name}` | {' '.join(tool.markers) or '—'} | {profiles} | {_cell(tool.summary)} |",
            )
        lines.append("")
    return "\n".join(lines)


def _render_markers_table(reg: Registry) -> str:
    lines = ["", "| Marker | Description |", "|---|---|"]
    lines += [f"| `{name}` | {_cell(desc)} |" for name, desc in reg.markers]
    lines.append("")
    return "\n".join(lines)


def _render_profiles_table(reg: Registry) -> str:
    lines = ["", "| Profile | Include | Exclude | Tools | Use case |", "|---|---|---|---|---|"]
    for profile in reg.profiles:
        include = " ".join(profile["include"]) or "everything"
        exclude = " ".join(profile["exclude"]) or "nothing"
        count = sum(1 for t in reg.tools if profile["name"] in t.profiles)
        lines.append(
            f"| `{profile['name']}` | {include} | {exclude} | {count} | {_cell(profile['description'])} |",
        )
    lines.append("")
    return "\n".join(lines)


def _render_contexts_table(reg: Registry) -> str:
    lines = ["", "| Context | Default profile | Description |", "|---|---|---|"]
    lines += [
        f"| `{c['name']}` | `{c['default_profile']}` | {_cell(c['description'])} |" for c in reg.contexts
    ]
    lines.append("")
    return "\n".join(lines)


def _render_modes_table(reg: Registry) -> str:
    lines = ["", "| Mode | Adds | Removes | Description |", "|---|---|---|---|"]
    lines += [
        f"| `{m['name']}` | {' '.join(m['add']) or '—'} | {' '.join(m['remove']) or '—'} "
        f"| {_cell(m['description'])} |"
        for m in reg.modes
    ]
    lines.append("")
    return "\n".join(lines)


RENDERERS = {
    "tool-inventory": _render_tool_inventory,
    "markers-table": _render_markers_table,
    "profiles-table": _render_profiles_table,
    "contexts-table": _render_contexts_table,
    "modes-table": _render_modes_table,
}


# ---------------------------------------------------------------------------
# Parsing, checking, rewriting
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Block:
    """One AUTOGEN block found in a file."""

    key: str
    body: str
    line: int


@dataclass(frozen=True)
class Ghost:
    """A backticked name that reads like a tool but is not registered."""

    token: str
    line: int


@dataclass(frozen=True)
class Problem:
    """One reason the build should break."""

    kind: str  # block | ghost | count | unknown-key | retired
    path: Path
    line: int
    detail: str
    # False when regenerating cannot help — the fix is a human editing prose.
    fixable: bool = True


def parse_blocks(text: str) -> list[Block]:
    return [
        Block(
            key=match.group("key"),
            body=match.group("body"),
            line=text.count("\n", 0, match.start()) + 1,
        )
        for match in _BLOCK_RE.finditer(text)
    ]


def governed_files(root: Path) -> list[Path]:
    """Every markdown file holding a COMPLETE AUTOGEN block.

    A complete block — matching START *and* END — is the opt-in, not the mere
    appearance of the marker text. The agentmemory analysis (knowledge base,
    ``knowledge/note/1591c8d133cb478dbace1fe32264dd84``) quotes the
    marker syntax while discussing another project, and a substring test pulled
    it in: the whole-file count rewrite then edited a QUOTATION of a
    third-party document, silently falsifying the source it was citing. A file
    that talks about the mechanism must not be governed by it.

    Symlinks are skipped: ``.claude/commands`` links into the hooks package, so
    following them would govern the same file twice (and would trip over links
    left dangling by a command that has since been renamed).
    """
    found: list[Path] = []
    for path in sorted(root.rglob("*.md")):
        if any(part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if parse_blocks(path.read_text(encoding="utf-8", errors="replace")):
            found.append(path)
    return found


def ghost_tool_mentions(text: str, reg: Registry) -> list[Ghost]:
    """Backticked names shaped like a tool call that no registered tool answers.

    The shape test is self-maintaining: a token is suspicious when its first
    underscore-segment is a verb some REAL tool starts with (``get_``, ``find_``,
    ``store_``…). Parameter names of real tools are exempt, so ``include_tests``
    and ``snippet_lines`` never trip it, while ``get_summaries`` does.
    """
    verbs = {name.split("_")[0] for name in reg.tool_names}
    known = set(reg.tool_names) | set(reg.param_names)
    ghosts: list[Ghost] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for span in _TICKED_RE.findall(line):
            match = _LEADING_IDENT_RE.match(span)
            if match is None:
                continue
            token = match.group(0)
            # ``import_knowledge.py`` is a module, ``mod.attr`` an attribute —
            # a dot after the identifier means it was never a tool call.
            if span[match.end() : match.end() + 1] == ".":
                continue
            if "_" not in token or token in known or token.split("_")[0] not in verbs:
                continue
            ghosts.append(Ghost(token=token, line=lineno))
    return ghosts


#: A call inside a fenced block: an identifier immediately followed by `(`. Deliberately NOT the
#: prose rule — backticks mean "a name in the MCP dictionary" and are rare inside a block, while a
#: call shape is what a demonstration looks like.
_CALL_RE = re.compile(r"\b([a-z][a-z0-9_]*)\s*\(")

#: Where a fenced block starts or ends. Both spellings, because these documents use both.
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")

#: Files whose history holds every name that was ever an MCP tool.
_TOOL_SOURCES = "services/mcp-server/src/mcp_server/tools/*.py"

#: A `def` within three lines of an `@mcp.tool` decorator, on any side of any diff.
_EVER_DECORATED_RE = re.compile(r"^[+ -]?\s*(?:async\s+)?def\s+([a-z][a-z0-9_]*)")


def retired_from_history(live: Sequence[str], root: Path = REPO_ROOT) -> tuple[str, ...]:
    """Names that were ONCE registered as MCP tools and are not registered now, as ``root``'s
    history knows them.

    DERIVED FROM GIT, never listed by hand. A hand-written list here would be the very registry
    the project's `Correctness must not depend on a hand-maintained registry` convention forbids —
    and it would rot in the quiet direction: a name dropped from the list simply stops being
    checked, and nothing says so. The record beside it (`RETIRED_RECORD`) is this answer written
    down by the generator, and `--check` refuses a record the history disagrees with.

    Why this predicate exists at all, and why it is not the one used in prose (AF-49). Inside a
    fenced block the shipped heuristic — "the first segment is a verb some real tool starts
    with" — has no discriminating power: measured on `docs/` it flags 16 tokens, of which 2 are
    real ghosts and 14 are internal functions and REST routes (`create_user`, `find_partition`,
    `read_text`…). The fence's language does not separate them either; that was measured and
    refuted. What separates them is history, which shape cannot see.

    ITS LIMIT, stated where it is read: this cannot catch a name that was never a tool. A
    hallucinated `get_architecture_summary` demonstrated in a block is invisible here. Prose
    keeps the verb-shape rule because there it does catch those; the trade is recall for
    precision exactly where recall was unusable.
    """
    proc = subprocess.run(  # noqa: S603,S607 - fixed argv, read-only
        ["git", "log", "--all", "-p", "--unified=1", "--", _TOOL_SOURCES],
        capture_output=True, text=True, check=False, cwd=str(root),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"could not read tool history (exit {proc.returncode})")
    ever: set[str] = set()
    window = 0
    for line in proc.stdout.splitlines():
        if "@mcp.tool" in line:
            window = 3
            continue
        if window:
            window -= 1
            match = _EVER_DECORATED_RE.match(line)
            if match is not None:
                ever.add(match.group(1))
                window = 0
    return tuple(sorted(ever - set(live)))


#: The retired names as this tree records them. A tree whose history starts after a deletion — a
#: published repository, a copy — knows the name only from here; the default run writes the record,
#: and ``--check`` holds it to the history wherever the history is present.
RETIRED_RECORD = Path("scripts/retired_mcp_tools.txt")

_RECORD_HEADER = (
    "# MCP tool names that were registered once and are not registered now.\n"
    "# Written by scripts/gen_skill_sections.py from this repository's history; regenerate it, "
    "do not edit it.\n"
)


def recorded_retired(root: Path = REPO_ROOT) -> set[str]:
    path = root / RETIRED_RECORD
    if not path.exists():
        return set()
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return {line for line in lines if line and not line.startswith("#")}


def retired_tool_names(live: Sequence[str], root: Path = REPO_ROOT) -> tuple[str, ...]:
    """What the history knows joined with what the tree records, minus what is registered now."""
    return tuple(sorted((set(retired_from_history(live, root)) | recorded_retired(root)) - set(live)))


def render_retired_record(reg: Registry) -> str:
    return _RECORD_HEADER + "".join(f"{name}\n" for name in reg.retired)


def retired_record_problems(root: Path, reg: Registry) -> list[Problem]:
    path = root / RETIRED_RECORD
    if path.exists() and path.read_text(encoding="utf-8") == render_retired_record(reg):
        return []
    recorded = recorded_retired(root)
    missing, stale = sorted(set(reg.retired) - recorded), sorted(recorded - set(reg.retired))
    return [
        Problem(
            kind="retired",
            path=path,
            line=1,
            detail=f"the record of retired MCP tools is not current — missing {missing or 'nothing'}, "
                   f"no longer retired {stale or 'nothing'}",
        ),
    ]


def write_retired_record(root: Path, reg: Registry) -> bool:
    """Write the record when it is not current; True when it was written."""
    if not retired_record_problems(root, reg):
        return False
    path = root / RETIRED_RECORD
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_retired_record(reg), encoding="utf-8")
    return True


def ghost_calls_in_fenced_blocks(text: str, retired: Sequence[str]) -> list[Ghost]:
    """Calls to a retired tool DEMONSTRATED inside a fenced block.

    Prose is untouched on purpose: it may discuss a deleted tool (017bc0b0). A block does not
    discuss, it demonstrates — so only a call shape counts, and a block that merely NAMES a
    retired tool while explaining its removal stays legal.
    """
    known = set(retired)
    if not known:
        return []
    ghosts: list[Ghost] = []
    inside = False
    for lineno, line in enumerate(text.splitlines(), 1):
        if _FENCE_RE.match(line):
            inside = not inside
            continue
        if not inside:
            continue
        for token in _CALL_RE.findall(line):
            if token in known:
                ghosts.append(Ghost(token=token, line=lineno))
    return ghosts


def check_text(path: Path, text: str, reg: Registry) -> list[Problem]:
    problems: list[Problem] = []
    for block in parse_blocks(text):
        renderer = RENDERERS.get(block.key)
        if renderer is None:
            problems.append(
                Problem(
                    kind="unknown-key",
                    path=path,
                    line=block.line,
                    detail=(
                        f"unknown AUTOGEN key '{block.key}' — nothing generates it, so this block "
                        f"is silently hand-maintained. Known keys: {', '.join(sorted(RENDERERS))}"
                    ),
                    fixable=False,
                ),
            )
            continue
        expected = renderer(reg)
        if block.body != expected:
            problems.append(
                Problem(
                    kind="block",
                    path=path,
                    line=block.line,
                    detail=f"AUTOGEN:{block.key} no longer matches the live tool registry",
                ),
            )
    problems += [
        Problem(
            kind="ghost",
            path=path,
            line=ghost.line,
            detail=f"`{ghost.token}` is not a registered MCP tool",
            fixable=False,
        )
        for ghost in ghost_tool_mentions(text, reg)
    ]
    problems += [
        Problem(
            kind="ghost",
            path=path,
            line=ghost.line,
            detail=(
                f"`{ghost.token}` is DEMONSTRATED as a call inside a fenced block, and it was "
                f"retired as an MCP tool — an example nobody can run"
            ),
            fixable=False,
        )
        for ghost in ghost_calls_in_fenced_blocks(text, reg.retired)
    ]
    live = len(reg.tools)
    for match in _COUNT_RE.finditer(text):
        if int(match.group(1)) != live:
            problems.append(
                Problem(
                    kind="count",
                    path=path,
                    line=text.count("\n", 0, match.start()) + 1,
                    detail=f"says {match.group(1)} MCP tools, the registry has {live}",
                ),
            )
    return problems


def check_repo(root: Path, reg: Registry) -> list[Problem]:
    problems: list[Problem] = []
    for path in governed_files(root):
        problems += check_text(path, path.read_text(encoding="utf-8"), reg)
    return problems


def format_problem(problem: Problem) -> str:
    try:
        where = problem.path.relative_to(REPO_ROOT)
    except ValueError:
        where = problem.path
    return f"DRIFT: {where}:{problem.line}: {problem.detail}"


def rewrite_text(text: str, reg: Registry) -> str:
    def replace(match: re.Match[str]) -> str:
        renderer = RENDERERS.get(match.group("key"))
        if renderer is None:
            return match.group(0)
        return match.group("start") + renderer(reg) + match.group("end")

    rewritten = _BLOCK_RE.sub(replace, text)
    return _COUNT_RE.sub(lambda m: f"{len(reg.tools)}{m.group('tail')}", rewritten)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _report_drift(root: Path, reg: Registry, files: Sequence[Path]) -> int:
    """``--check``: print every drift and answer 1, or say there is none."""
    problems = check_repo(root, reg) + retired_record_problems(root, reg)
    for problem in problems:
        print(format_problem(problem), file=sys.stderr)
    if not problems:
        print(f"{len(files)} governed files, {len(reg.tools)} tools, no drift")
        return 0
    if any(p.fixable for p in problems):
        print("\nRun `uv run python scripts/gen_skill_sections.py` to regenerate.", file=sys.stderr)
    if any(not p.fixable for p in problems):
        print(
            "Entries above without a generated block must be fixed by hand: "
            "delete the mention or correct the name.",
            file=sys.stderr,
        )
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="report drift and exit non-zero, change nothing")
    parser.add_argument("--dump-registry", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="repository root to scan")
    args = parser.parse_args(argv)

    if args.dump_registry:
        sys.stdout.write(_dump_the_open_build())
        return 0

    reg = load_registry()
    files = governed_files(args.root)
    if not files:
        print(f"no AUTOGEN blocks found under {args.root}", file=sys.stderr)
        return 1

    if args.check:
        return _report_drift(args.root, reg, files)

    changed = []
    for path in files:
        original = path.read_text(encoding="utf-8")
        updated = rewrite_text(original, reg)
        if updated != original:
            path.write_text(updated, encoding="utf-8")
            changed.append(path)
    for path in changed:
        print(f"regenerated {path.relative_to(args.root)}")
    print(f"{len(changed)} of {len(files)} governed files updated ({len(reg.tools)} tools)")
    if write_retired_record(args.root, reg):
        print(f"regenerated {RETIRED_RECORD} ({len(reg.retired)} retired tools)")

    remaining = [p for p in check_repo(args.root, reg) if not p.fixable]
    for problem in remaining:
        print(format_problem(problem), file=sys.stderr)
    if remaining:
        print(
            "\nThe above cannot be generated — hand-written prose names tools that do not exist.",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
