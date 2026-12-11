"""The version a reader holds is the version graph-service matches (KC-0.1, KC-0.4).

Both ends key what a reader holds by `delivery_key(fqn, content_hash)`: the hooks name what they
showed WHOLE, graph-service matches what it is about to send (`redelivery.without_held`). Each end
was tested against rows its author typed, `content_hash` included — and the version died between
them twice. Found 2026-09-30 by `test_no_delivery_column_is_computed_for_nobody` and by a render
gate whose scenario stopped withholding, not by any test written for KC-0.1:

* the shaper every delivery road passes through (`knowledge.reads._entry_summary`) did not carry it, so
  the Read hook's payload had none and BOTH ends keyed every entry over the empty version — a key
  that equals itself forever, so an entry edited since the reader saw it was withheld as held;
* the brief's typed hop (`rag.v1.KnowledgeItem`) did not declare it, so `brief_me_on` printed no
  version and a read through it could never match the Read hook's key.

So nothing below types a version into an ENTRY. It is put where it lives — in the row the delivery
query returns, which `test_every_delivery_road_asks_for_the_version` holds the query to asking
for — and everything after that is the product's own code: graph-service's delivery functions over
a repository that answers by the real Cypher, the rag and gateway mappers across a real proto round
trip, the MCP formatters, and the hooks' own parsers.

WHAT TURNS THESE RED: drop `content_hash` from a delivery query, from `_entry_summary`, from
`rag.v1.KnowledgeItem`, from either mapper or from a formatter; let `without_held`, the Read hook's
ledger or `council-hooks knowledge-read` key an entry over the empty version.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.rag.v1 import KnowledgeItem
from ai_council_shared.knowledge_redelivery import delivery_key
from api_gateway.routes import enforcement as gateway
from graph_service.domain import context, file_scope
from graph_service.domain.knowledge import queries as knowledge_queries
from graph_service.domain.knowledge import reads as knowledge_reads
from mcp_server.tools.enforcement import _fmt_brief
from mcp_server.tools.knowledge_tool import _format_knowledge_entry
from rag_service import servicer as rag

from tests.council_hooks_program import held_after_read
from tests.unit.test_graph_service.context_repository import context_repository
from tests.unit.test_hooks.file_context_route import HookRender

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"

PROJECT = "3e6b1f0a-8c2d-4f57-9a31-0d4e5c7b2a19"
FQN = f"{PROJECT}::knowledge/decision/5f1c2e3d4b6a47989a0b1c2d3e4f5a6b"
FILE = "src/main.py"
FILE_FQN = f"{PROJECT}::file/src/main.py"
MODULE = f"{PROJECT}::python_module/src.main"
V1 = hashlib.sha256(b"the body as it was shown").hexdigest()
V2 = hashlib.sha256(b"the body as it was corrected").hexdigest()


def _row(version: str) -> dict[str, Any]:
    """The entry as a delivery query RETURNS it: the version is the node's own column."""
    return {
        "fqn": FQN, "type": "decision", "title": "Drafts never reach delivery",
        "content": "A draft is shown to its author and to nobody else.", "format": "markdown",
        "content_hash": version, "candidates": 1, "tags": [], "affected_patterns": [],
    }


def _wire(value: Any) -> Any:
    """What crosses a JSON hop — graph-service's `_json_resp`, the gateway's dict passthrough."""
    return json.loads(json.dumps(value))


async def _context(version: str, held: frozenset[str] = frozenset()) -> dict[str, Any]:
    repo = context_repository(
        PROJECT, path=FILE, file_fqn=FILE_FQN, modules=[MODULE], knowledge_rows=[_row(version)],
    )
    return _wire(await context.get_context_for_path(repo, PROJECT, FILE, held=held))


# --------------------------------------------------------------------------------------------
# The hooks' own code, loaded the way they run
# --------------------------------------------------------------------------------------------

def _hook_module(name: str, file: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, HOOKS / file)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _read_hook_ledger(
    payload: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: ARG001
    capsys: pytest.CaptureFixture[str],  # noqa: ARG001
) -> dict[str, str]:
    """Render ``payload`` with the Read hook's renderer (mcp-server's since HK-1.2), as `context.sh`
    asks for it; fqn -> key the shown-ledger the hook writes names as shown whole."""
    window = tmp_path / "window"
    window.mkdir(exist_ok=True)
    (window / "knowledge-shown").write_text("", encoding="utf-8")
    laid = HookRender(window).laid(payload)
    assert payload["knowledge"][0]["content"] in laid.text, (
        "the scenario no longer shows the body whole — it proves nothing about holding it"
    )
    ledger: dict[str, str] = {}
    for line in laid.knowledge.splitlines():
        fields = line.split()
        if fields:
            ledger[fields[0]] = fields[1] if len(fields) > 1 else ""
    return ledger


def _read_hook_keys(tool: str, printed: str) -> list[str]:
    """The keys `council-hooks knowledge-read` records for what an MCP tool printed."""
    return [key for _, key in held_after_read(tool.removeprefix("mcp__ai-council__"), printed)]


def _withheld(payload: dict[str, Any]) -> list[str]:
    return [str(w.get("fqn")) for w in payload.get("withheld") or []]


def _delivered(payload: dict[str, Any]) -> list[str]:
    return [str(k.get("fqn")) for k in payload.get("knowledge") or []]


# --------------------------------------------------------------------------------------------
# The producer asks for it
# --------------------------------------------------------------------------------------------

def test_every_delivery_road_asks_for_the_version() -> None:
    """Derived from the module: every query named as a delivery query, and the single read.

    The rows below carry a version only because these queries ask for one; a query that stops
    asking makes every row it returns key over the empty version again.
    """
    from tests.knowledge_modules import knowledge_namespace

    names = knowledge_namespace()
    delivery = [
        name for name in names
        if name.startswith("KNOWLEDGE_FOR_") and name.endswith("_CYPHER")
    ]
    assert len(delivery) >= 3, "delivery queries are named by convention; the convention moved"
    for name in [*delivery, "GET_KNOWLEDGE_CYPHER"]:
        # The head's hash, or the chosen text's (`revision_select.SELECTED_TEXT` as ``text``, BR-4.4).
        assert re.search(r"\b(?:k|text)\.content_hash AS content_hash\b", str(names[name])), (
            f"{name} hands entries over without saying which version they are"
        )


# --------------------------------------------------------------------------------------------
# Road 1: the Read hook
# --------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_body_the_read_hook_showed_whole_is_held_on_the_next_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    ledger = _read_hook_ledger(await _context(V1), tmp_path, monkeypatch, capsys)

    assert ledger.get(FQN) == delivery_key(FQN, V1), (
        "the Read hook did not name the version it showed — the payload lost it on the way"
    )
    again = await _context(V1, held=frozenset({ledger[FQN]}))
    assert _withheld(again) == [FQN] and not _delivered(again), (
        "the server did not recognise the version the reader holds"
    )


@pytest.mark.asyncio
async def test_an_entry_edited_since_the_reader_saw_it_arrives_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """The half a key over the empty version gets wrong: it matches every version of the entry."""
    ledger = _read_hook_ledger(await _context(V1), tmp_path, monkeypatch, capsys)

    edited = await _context(V2, held=frozenset({ledger[FQN]}))

    assert _delivered(edited) == [FQN] and not _withheld(edited), (
        "an entry corrected after the reader saw it was withheld as already held"
    )


@pytest.mark.asyncio
async def test_a_row_without_a_version_is_never_held() -> None:
    """The sentinel: a row whose query named no version cannot be matched, whatever is held."""
    held = frozenset({delivery_key(FQN, "")})

    payload = await _context("", held=held)

    assert _delivered(payload) == [FQN] and not _withheld(payload)


@pytest.mark.asyncio
async def test_the_read_hook_claims_no_version_it_was_not_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Shown whole, but with no version named: the fqn is recorded as shown and nothing as held."""
    ledger = _read_hook_ledger(await _context(""), tmp_path, monkeypatch, capsys)

    assert FQN in ledger, "the entry was shown and must still be recorded as shown"
    assert ledger[FQN] == "", "a key over the empty version claims every version of the entry"


# --------------------------------------------------------------------------------------------
# Road 2: brief_me_on, through the typed hop
# --------------------------------------------------------------------------------------------

def _brief_repository(version: str) -> AsyncMock:
    """The context double, answering the two queries a brief asks besides it."""
    repo = context_repository(PROJECT, path=FILE, file_fqn=FILE_FQN, modules=[MODULE])
    inner = repo.query.side_effect

    async def query(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == file_scope.ENTITY_FILE_CYPHER:
            return [{"file": FILE_FQN, "modules": [MODULE]}]
        if cypher == knowledge_queries.KNOWLEDGE_FOR_BRIEFING_CYPHER:
            return [_row(version)]
        return await inner(cypher, **params)

    repo.query = AsyncMock(side_effect=query)
    return repo


@pytest.mark.asyncio
async def test_a_body_a_brief_gave_whole_is_held_by_the_read_hook() -> None:
    entries = _wire(await knowledge_reads.get_knowledge_for_briefing(_brief_repository(V1), PROJECT, FILE_FQN))
    # rag-service → api-gateway is a TYPED message: built by rag's one constructor, serialised,
    # parsed, and read by the gateway's one mapper into the schema the agent's tool receives.
    wire = [KnowledgeItem().parse(bytes(rag._knowledge_item(e))) for e in entries]
    shown = [gateway._knowledge_item(item).model_dump() for item in wire]
    printed = _fmt_brief({"target_fqn": FILE_FQN, "target_type": "File", "knowledge": shown})

    keys = _read_hook_keys("mcp__ai-council__brief_me_on", printed)

    assert keys == [delivery_key(FQN, V1)], (
        "the brief handed the body over without its version, so the reader's hook cannot say it "
        "holds it"
    )
    after = await _context(V1, held=frozenset(keys))
    assert _withheld(after) == [FQN], "the Read hook sent a body the brief had already given whole"


@pytest.mark.asyncio
async def test_a_brief_entry_without_a_version_is_not_recorded_as_held() -> None:
    entries = _wire(await knowledge_reads.get_knowledge_for_briefing(_brief_repository(""), PROJECT, FILE_FQN))
    shown = [gateway._knowledge_item(rag._knowledge_item(e)).model_dump() for e in entries]
    printed = _fmt_brief({"target_fqn": FILE_FQN, "target_type": "File", "knowledge": shown})

    assert FQN in printed, "the scenario no longer hands the entry over — it proves nothing"
    assert _read_hook_keys("mcp__ai-council__brief_me_on", printed) == []


# --------------------------------------------------------------------------------------------
# Road 3: get_knowledge
# --------------------------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_a_whole_get_knowledge_read_is_held_by_the_read_hook() -> None:
    async def query(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        # The other reads add sections (rationale, promotion drafts) that play no part here.
        return [_row(V1)] if cypher == knowledge_queries.GET_KNOWLEDGE_CYPHER else []

    repo = AsyncMock()
    repo.query = AsyncMock(side_effect=query)
    entry = _wire(await knowledge_reads.get_knowledge(repo, PROJECT, FQN))
    printed = _format_knowledge_entry(FQN.split("::", 1)[1], entry)

    keys = _read_hook_keys("mcp__ai-council__get_knowledge", printed)

    assert keys == [delivery_key(FQN, V1)]
    after = await _context(V1, held=frozenset(keys))
    assert _withheld(after) == [FQN], "the Read hook sent a body the reader had just read whole"
