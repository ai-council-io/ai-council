"""Smoke leg 16zk, driven offline: green on a schema whose entries declare every property, red on one
that does not, red on a schema the stand cannot give.

The leg is sourced for real, against the real export registry (which names the properties). Only the
stand is a stand-in: a `smoke_curl` that answers the project listing and the entry reads from files
this test writes. The schema it serves is built here the way the knowledge base holds it — an index
whose table names one article, the article carrying the pointers of the parts that moved to entries
of their own and the `:Convention { … }` block that never left it — and every property list is built
from the REAL registry rather than typed here. Whether the REAL schema's pointers parse is the job of
`tests/integration/test_graph_schema_documents_node_properties.py`, on a stand.
"""

from __future__ import annotations

import json
import os
import subprocess
import textwrap
from pathlib import Path

import pytest
from ai_council_shared.export.fields import NODE_FIELDS, Kind

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "schema-entry-leg.sh"
PROJECT_ID = "p-schema"
#: The schema index the leg reads, and the one article this stand-in schema consists of.
INDEX = "knowledge/note/1149a495468347efa78da9a106d06e8a"
ARTICLE = "knowledge/note/" + "a" * 32
#: Labels whose block moved to an entry of its own, and where (stand-in addresses). `Branch` is not in
#: the registry: the leg can say only that its entry is found.
MOVED = {
    "KnowledgeEntry": "knowledge/note/" + "1" * 32,
    "Branch": "knowledge/note/" + "2" * 32,
    "KnowledgeReviewState": "knowledge/note/" + "3" * 32,
    # In the registry since format 1.4 (BR-4.3d-1); its block lives in its own entry, as on the stand.
    "KnowledgeRevision": "knowledge/note/" + "4" * 32,
}


def _declared(label: str) -> list[str]:
    props = {f.prop for f in NODE_FIELDS.get(label, ()) if f.kind is not Kind.EDGE}
    props.discard("fqn")
    return sorted(p for p in props if not p.startswith("_"))


def _block(label: str, *, leave_out: str = "") -> str:
    lines = [f"  {prop}: String," for prop in _declared(label) if prop != leave_out]
    return ":" + label + " {\n" + "\n".join(lines) + "\n}\n"


def _entry(label: str, *, leave_out: str = "") -> str:
    return json.dumps({"content": "intro\n```\n" + _block(label, leave_out=leave_out) + "```\n"})


def _article(*, leave_out: str = "") -> str:
    """The schema's own article: the pointers of the moved parts, and the block that never moved."""
    pointers = "".join(
        f":{label} — свойства узла перенесены в базу знаний 2026-11-17:\n  {fqn}\n\n" for label, fqn in MOVED.items()
    )
    return json.dumps({"content": pointers + "```\n" + _block("Convention", leave_out=leave_out) + "```\n"})


def _stand(changes: dict[str, str] | None = None, *, drop: tuple[str, ...] = ()) -> dict[str, str]:
    """The knowledge base as the leg meets it: the index, the article and one entry per moved label."""
    entries = {
        INDEX: json.dumps({"content": f"| № | статья |\n|---|---|\n| 0 | `{ARTICLE}` |\n"}),
        ARTICLE: _article(),
        **{fqn: _entry(label) for label, fqn in MOVED.items()},
    }
    for fqn in drop:
        entries.pop(fqn)
    for label, body in (changes or {}).items():
        entries[MOVED.get(label, ARTICLE)] = body
    return entries


def _run(tmp_path: Path, entries: dict[str, str], *, projects: str | None = None, leg: Path = LEG) -> str:
    """Source the real leg with a stand-in stand; return what it printed."""
    listing = tmp_path / "projects.json"
    listing.write_text(
        projects if projects is not None else json.dumps({"projects": [{"id": PROJECT_ID, "name": "ai_council"}]}),
        encoding="utf-8",
    )
    reads = tmp_path / "entries"
    reads.mkdir(exist_ok=True)
    for fqn, body in entries.items():
        (reads / fqn.replace("/", "_")).write_text(body, encoding="utf-8")
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""; BASE=http://stand
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        smoke_curl() {{
          local url="${{@: -1}}"
          case "$url" in
            *"/api/v1/projects?all_companies=true") cat "{listing}" ;;
            *"/knowledge/"*) f="{reads}/$(echo "${{url#*/knowledge/}}" | tr '/' '_')"
                             [ -f "$f" ] && cat "$f" || echo '{{"detail":"Not Found"}}' ;;
            *) echo '{{}}' ;;
          esac
        }}
        source {leg}
        schema_entry_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    # The smoke runs from a plain shell, not from `uv run`: with the workspace venv first on PATH a
    # leg calling bare python3 reads the registry here and nothing on the stand — which is how the
    # first version of this leg passed this module and failed live.
    environment["PATH"] = os.pathsep.join(
        part for part in environment.get("PATH", "").split(os.pathsep) if ".venv" not in part
    )
    environment.pop("VIRTUAL_ENV", None)
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_the_stand_in_schema_names_a_moved_label_the_registry_declares() -> None:
    """If no moved label were one the registry declares, the declaration marker would judge nothing
    about a moved entry, and every red below about one would be unreachable."""
    assert set(MOVED) & set(NODE_FIELDS), "no moved label is one the registry declares"
    assert set(NODE_FIELDS) - set(MOVED), "every registry label moved: the in-article judgement is untested"


def test_a_schema_declaring_every_property_passes_both(tmp_path: Path) -> None:
    """The control: without it, the reds below could come from a leg that fails always."""
    out = _run(tmp_path, _stand())

    assert "PASS  schema-entry[found]" in out, out
    assert "PASS  schema-entry[declares-every-property]" in out, out
    assert "TOTALS pass=2 fail=0 warn=0" in out, out
    assert "exit=0" in out, out


def test_a_moved_entry_missing_a_property_fails_the_declaration_marker(tmp_path: Path) -> None:
    label, fqn = next((label, fqn) for label, fqn in MOVED.items() if label in NODE_FIELDS)
    dropped = _declared(label)[-1]

    out = _run(tmp_path, _stand({label: _entry(label, leave_out=dropped)}))

    assert "PASS  schema-entry[found]" in out, out
    assert "FAIL  schema-entry[declares-every-property]" in out, out
    assert dropped in out and fqn in out, "the red names the entry and the property it does not declare"
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_registry_label_whose_block_stays_in_the_schema_is_judged_there(tmp_path: Path) -> None:
    """`:Convention` never moved to an entry: the unit gate that read the file for it is gone, so the
    leg is what holds its block in the release gate."""
    label = next(label for label in NODE_FIELDS if label not in MOVED)
    dropped = _declared(label)[-1]

    out = _run(tmp_path, _stand({label: _article(leave_out=dropped)}))

    assert "FAIL  schema-entry[declares-every-property]" in out, out
    assert f":{label}" in out and dropped in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize("projects", [None, json.dumps({"projects": []})], ids=["entry-absent", "project-absent"])
def test_a_schema_the_stand_cannot_give_fails_the_found_marker(tmp_path: Path, projects: str | None) -> None:
    out = _run(tmp_path, {}, projects=projects)

    assert "FAIL  schema-entry[found]" in out, out
    assert "schema-entry[declares-every-property]" not in out, "a property check without the schema judges nothing"
    assert "exit=0" in out, out


def test_an_article_the_index_names_and_the_stand_lacks_fails_the_found_marker(tmp_path: Path) -> None:
    out = _run(tmp_path, _stand(drop=(ARTICLE,)))

    assert "FAIL  schema-entry[found]" in out, out
    assert f"UNREADABLE {ARTICLE}" in out, "the red names the article it could not read"
    assert "schema-entry[declares-every-property]" not in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize("label", sorted(MOVED))
def test_each_moved_part_is_read_by_its_own_pointer(tmp_path: Path, label: str) -> None:
    """Every pointer in the schema is read on the stand, the registry's label or not: when only this
    label's entry is missing, `found` is red and names it. With every entry missing at once, a leg
    that skipped the labels the registry does not declare would still be red — on `:KnowledgeEntry`
    alone — and no case would show that `:Branch` is read at all."""
    out = _run(tmp_path, _stand(drop=(MOVED[label],)))

    assert "FAIL  schema-entry[found]" in out, out
    assert f":{label} → {MOVED[label]} not readable" in out, out
    assert "exit=0" in out, out


def test_an_unreadable_registry_is_named_not_read_as_a_missing_block(tmp_path: Path) -> None:
    """The registry is one half of the comparison; when it reads nothing, the red must say so
    instead of blaming the entry — the shape the leg's first version had on the live stand."""
    shadow = tmp_path / "repo"
    (shadow / "scripts" / "internal").mkdir(parents=True)
    (shadow / "scripts" / "internal" / LEG.name).write_text(LEG.read_text(encoding="utf-8"), encoding="utf-8")
    # No workspace here: `uv run --no-sync` finds no project, so the registry cannot be imported.
    out = _run(tmp_path, _stand(), leg=shadow / "scripts" / "internal" / LEG.name)

    assert "PASS  schema-entry[found]" in out, out
    assert "FAIL  schema-entry[declares-every-property]" in out, out
    assert "could not be read" in out, out


def test_switched_off_is_a_declared_skip() -> None:
    driver_out = subprocess.run(
        ["bash", "-c", textwrap.dedent(f"""\
            set -euo pipefail
            PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""
            c() {{ shift; echo "$*"; }}
            warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
            source {LEG}
            schema_entry_leg
            echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
        """)],
        cwd=str(REPO), env={**os.environ, "SMOKE_SCHEMA_ENTRY_LEG": "0"},
        capture_output=True, text=True, timeout=60, check=False,
    ).stdout

    assert "SKIP  schema entry leg (SMOKE_SCHEMA_ENTRY_LEG=0)" in driver_out, driver_out
    assert "TOTALS pass=0 fail=0 warn=0" in driver_out, "a switch is a declared skip, not a degradation"
