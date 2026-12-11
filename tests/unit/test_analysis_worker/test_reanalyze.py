"""Tests for analysis_worker.reanalyze module."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from ai_council_plugins.context import Language
from ai_council_plugins.runner import run_analysis_collected
from ai_council_proto.ai_council.graph.v1 import BatchUpsertResponse, GraphServiceStub, QueryResponse
from ai_council_shared.graph_batch import EdgeRow, NodeRow, decode_rows
from analysis_worker.reanalyze import (
    SUPPORTED_EXTENSIONS,
    ReanalyzeResult,
    _detect_language,
    _extract_module_fqn,
    _first_non_none,
    reanalyze_file,
)

from tests.graph_query_doubles import query_reply
from tests.unit.grpc_stub_seam import fake_create_stub
from tests.unit.test_plugins.method_calling_its_sibling import A_CALL

# --- _detect_language ---


class TestDetectLanguage:
    def test_python(self) -> None:
        assert _detect_language(Path("main.py")) == Language.PYTHON

    def test_typescript(self) -> None:
        assert _detect_language(Path("app.ts")) == Language.TYPESCRIPT

    def test_tsx(self) -> None:
        assert _detect_language(Path("component.tsx")) == Language.TYPESCRIPT

    def test_javascript(self) -> None:
        assert _detect_language(Path("index.js")) == Language.JAVASCRIPT

    def test_jsx(self) -> None:
        assert _detect_language(Path("app.jsx")) == Language.JAVASCRIPT

    def test_php(self) -> None:
        assert _detect_language(Path("Controller.php")) == Language.PHP

    def test_unsupported(self) -> None:
        assert _detect_language(Path("style.css")) is None

    def test_no_extension(self) -> None:
        assert _detect_language(Path("Makefile")) is None

    def test_markdown(self) -> None:
        assert _detect_language(Path("README.md")) is None


# --- SUPPORTED_EXTENSIONS ---


class TestSupportedExtensions:
    def test_contains_py(self) -> None:
        assert ".py" in SUPPORTED_EXTENSIONS

    def test_contains_ts(self) -> None:
        assert ".ts" in SUPPORTED_EXTENSIONS
        assert ".tsx" in SUPPORTED_EXTENSIONS

    def test_contains_js(self) -> None:
        assert ".js" in SUPPORTED_EXTENSIONS
        assert ".jsx" in SUPPORTED_EXTENSIONS

    def test_contains_php(self) -> None:
        assert ".php" in SUPPORTED_EXTENSIONS

    def test_no_css(self) -> None:
        assert ".css" not in SUPPORTED_EXTENSIONS


# --- _extract_module_fqn ---


class TestExtractModuleFqn:
    def test_python_module(self) -> None:
        from ai_council_plugins.context import NodeData

        nodes = [
            NodeData(fqn="proj::file/main.py", label="File", properties={}),
            NodeData(fqn="proj::python_module/main", label="PythonModule", properties={}),
        ]
        assert _extract_module_fqn(nodes) == "proj::python_module/main"

    def test_ts_module(self) -> None:
        from ai_council_plugins.context import NodeData

        nodes = [
            NodeData(fqn="proj::ts_module/app", label="TSModule", properties={}),
        ]
        assert _extract_module_fqn(nodes) == "proj::ts_module/app"

    def test_php_file(self) -> None:
        from ai_council_plugins.context import NodeData

        nodes = [
            NodeData(fqn="proj::php_file/Controller", label="PHPFile", properties={}),
        ]
        assert _extract_module_fqn(nodes) == "proj::php_file/Controller"

    def test_no_module_node(self) -> None:
        from ai_council_plugins.context import NodeData

        nodes = [
            NodeData(fqn="proj::file/main.py", label="File", properties={}),
        ]
        assert _extract_module_fqn(nodes) is None

    def test_empty_nodes(self) -> None:
        assert _extract_module_fqn([]) is None


# --- _first_non_none ---


class TestFirstNonNone:
    def test_first_result(self) -> None:
        from ai_council_plugins.context import AnalysisResult

        r = AnalysisResult(layer="L1", language=Language.PYTHON)
        assert _first_non_none([r]) is r

    def test_skips_none(self) -> None:
        from ai_council_plugins.context import AnalysisResult

        r = AnalysisResult(layer="L1", language=Language.PYTHON)
        assert _first_non_none([None, r]) is r

    def test_all_none(self) -> None:
        assert _first_non_none([None, None]) is None

    def test_empty(self) -> None:
        assert _first_non_none([]) is None

    def test_non_analysis_result(self) -> None:
        assert _first_non_none(["not a result"]) is None


# --- ReanalyzeResult ---


class TestReanalyzeResult:
    def test_defaults(self) -> None:
        r = ReanalyzeResult()
        assert r.nodes_stored == 0
        assert r.edges_stored == 0
        assert r.vectors_stored == 0
        assert r.cascade_files == 0
        assert r.stale_fqns == 0
        assert r.errors == []

    def test_with_values(self) -> None:
        r = ReanalyzeResult(nodes_stored=10, edges_stored=5, cascade_files=2)
        assert r.nodes_stored == 10
        assert r.edges_stored == 5
        assert r.cascade_files == 2


# ---------------------------------------------------------------------------
# reanalyze_file — every file is a graph entity, parsed or not
# ---------------------------------------------------------------------------


class _FakeGraphStub:
    """Records everything the worker sends to graph-service."""

    def __init__(self, existing_fqns: set[str] | None = None) -> None:
        self.existing_fqns = existing_fqns or set()
        self.queries: list[tuple[str, dict[str, object]]] = []
        self.upserted_nodes: list[NodeRow] = []
        self.upserted_edges: list[EdgeRow] = []
        self.rebound_fqns: list[str] | None = None

    async def query(self, request: object) -> QueryResponse:
        cypher = request.cypher  # type: ignore[attr-defined]
        self.queries.append((cypher, dict(request.parameters)))  # type: ignore[attr-defined]
        # Only the "existing entity FQNs for this file" probe returns rows — recognised as the
        # production constant itself, never by a fragment of its text. A fragment breaks in
        # silence when the query is rewritten: the fake then answers "no entities" to every test
        # that seeded some, and the tests about stale cleanup pass on nothing.
        from analysis_worker.reanalyze import _FILE_ENTITY_FQNS_CYPHER  # noqa: PLC0415

        if cypher == _FILE_ENTITY_FQNS_CYPHER:
            return query_reply(*({"fqn": f} for f in sorted(self.existing_fqns)))
        return query_reply()

    async def batch_upsert(self, request: object) -> object:
        # The rows as graph-service reads them (ADR-190) — decoded by the one codec.
        nodes, edges = decode_rows(request.rows)  # type: ignore[attr-defined]
        self.upserted_nodes.extend(nodes)
        self.upserted_edges.extend(edges)
        return BatchUpsertResponse(upserted_nodes=len(nodes), created_edges=len(edges))

    async def rebind_entities(self, request: object) -> None:
        self.rebound_fqns = list(request.fqns)  # type: ignore[attr-defined]


@pytest.fixture
def graph_stub() -> _FakeGraphStub:
    return _FakeGraphStub()


@pytest.fixture
def wire_worker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, graph_stub: _FakeGraphStub,
) -> Path:
    """Point reanalyze_file at a temp project and a fake graph-service."""
    from analysis_worker import reanalyze as mod

    async def _project_path(_pid: str) -> Path:
        return tmp_path

    async def _no_vectors(_fqns: set[str]) -> None:
        return None

    async def _no_vector_store(_pid: str, _nodes: list[object]) -> int:
        return 0

    monkeypatch.setattr(mod, "_get_project_path", _project_path)
    monkeypatch.setattr(mod, "_delete_vectors_for_old_fqns", _no_vectors)
    monkeypatch.setattr(mod, "_store_vector_results", _no_vector_store)
    monkeypatch.setattr(
        mod, "create_stub", fake_create_stub(GraphServiceStub=graph_stub),
    )
    monkeypatch.setattr(mod, "close_channel_safely", AsyncMock())
    return tmp_path


def _upserted_fqns(stub: _FakeGraphStub) -> set[str]:
    return {n.fqn for n in stub.upserted_nodes}


class TestUnparsedFilesBecomeEntities:
    """A file is a graph entity whether or not we can parse it.

    Only full analysis used to inventory every file (L0_filesystem); the
    incremental path bailed out on any extension without a tree-sitter
    grammar. A shell script created between two full analyses was therefore
    invisible to the graph — and to every rule and knowledge entry bound to
    it.
    """

    @pytest.mark.asyncio
    async def test_shell_script_gets_a_file_node(
        self, wire_worker: Path, graph_stub: _FakeGraphStub,
    ) -> None:
        hooks = wire_worker / "scripts" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "kb-gate.sh").write_text("#!/bin/bash\nexit 0\n")

        result = await reanalyze_file("p1", "scripts/hooks/kb-gate.sh")

        assert "p1::file/scripts/hooks/kb-gate.sh" in _upserted_fqns(graph_stub)
        assert result.nodes_stored > 0
        assert not result.errors

    @pytest.mark.asyncio
    async def test_ancestor_directories_are_created(
        self, wire_worker: Path, graph_stub: _FakeGraphStub,
    ) -> None:
        docs = wire_worker / "docs"
        docs.mkdir()
        (docs / "adr.md").write_text("# ADR\n")

        await reanalyze_file("p1", "docs/adr.md")

        fqns = _upserted_fqns(graph_stub)
        assert "p1::directory/docs" in fqns
        assert "p1::directory/." in fqns

    @pytest.mark.asyncio
    async def test_new_file_is_rebound_to_conventions_and_knowledge(
        self, wire_worker: Path, graph_stub: _FakeGraphStub,
    ) -> None:
        """A brand-new file never had APPLIES_TO/DOCUMENTS edges — bind them now.

        Without this the file would appear in the graph but still receive no
        rules, which is the symptom that started this: editing a hook script
        delivered no convention.
        """
        (wire_worker / "run.sh").write_text("#!/bin/bash\n")

        await reanalyze_file("p1", "run.sh")

        assert graph_stub.rebound_fqns is not None
        assert "p1::file/run.sh" in graph_stub.rebound_fqns

    @pytest.mark.asyncio
    async def test_gitignored_file_is_not_indexed(
        self, wire_worker: Path, graph_stub: _FakeGraphStub,
    ) -> None:
        """The incremental graph must not contain what a full scan excludes."""
        (wire_worker / ".gitignore").write_text("*.log\n")
        (wire_worker / "debug.log").write_text("noise")

        result = await reanalyze_file("p1", "debug.log")

        assert graph_stub.upserted_nodes == []
        assert graph_stub.rebound_fqns is None
        assert result.nodes_stored == 0

    @pytest.mark.asyncio
    async def test_deleted_shell_script_is_cleaned_up(
        self, monkeypatch: pytest.MonkeyPatch, wire_worker: Path,
    ) -> None:
        """Deletion used to be unreachable for unparsed files: the language
        check returned before the deletion branch, leaving a stale node."""
        from analysis_worker import reanalyze as mod

        stub = _FakeGraphStub(existing_fqns={"p1::file/gone.sh"})
        monkeypatch.setattr(
            mod, "create_stub", fake_create_stub(GraphServiceStub=stub),
        )

        result = await reanalyze_file("p1", "gone.sh")

        deletes = [c for c, _ in stub.queries if "DETACH DELETE" in c]
        assert any(":File" in c for c in deletes)
        assert result.stale_fqns == 1
        assert stub.upserted_nodes == []


class TestFileNodeIdentityIsStable:
    """The :File node must survive a re-analysis of its own file.

    Conventions (APPLIES_TO) and knowledge (DOCUMENTS) point AT the File
    node. DETACH DELETE severs those inbound edges, so re-creating the node
    on every edit silently unbinds the file — the same defect already fixed
    for the full-analysis path (storage.py, "M15").
    """

    @pytest.mark.asyncio
    async def test_existing_file_node_is_not_detach_deleted(
        self, monkeypatch: pytest.MonkeyPatch, wire_worker: Path,
    ) -> None:
        from analysis_worker import reanalyze as mod

        stub = _FakeGraphStub(existing_fqns={"p1::file/keep.sh"})
        monkeypatch.setattr(
            mod, "create_stub", fake_create_stub(GraphServiceStub=stub),
        )
        (wire_worker / "keep.sh").write_text("#!/bin/bash\n")

        await reanalyze_file("p1", "keep.sh")

        file_deletes = [
            c for c, _ in stub.queries
            if "DETACH DELETE" in c and ":File" in c
        ]
        assert file_deletes == []
        # The node is refreshed in place instead.
        assert "p1::file/keep.sh" in _upserted_fqns(stub)

    @pytest.mark.asyncio
    async def test_surviving_file_node_is_not_marked_stale(
        self, monkeypatch: pytest.MonkeyPatch, wire_worker: Path,
    ) -> None:
        from analysis_worker import reanalyze as mod

        stub = _FakeGraphStub(existing_fqns={"p1::file/keep.sh"})
        monkeypatch.setattr(
            mod, "create_stub", fake_create_stub(GraphServiceStub=stub),
        )
        (wire_worker / "keep.sh").write_text("#!/bin/bash\n")

        result = await reanalyze_file("p1", "keep.sh")

        assert result.stale_fqns == 0


class TestParsedFilesStillRunPlugins:
    @pytest.mark.asyncio
    async def test_python_file_runs_language_plugins(
        self, monkeypatch: pytest.MonkeyPatch, wire_worker: Path,
        graph_stub: _FakeGraphStub,
    ) -> None:
        from analysis_worker import reanalyze as mod

        seen: list[str] = []

        async def _fake_plugins(
            _pid: str, _root: Path, file_path: Path, language: Language,
            _meta: dict[str, object],
        ) -> tuple[list[object], list[object]]:
            seen.append(f"{file_path.name}:{language.value}")
            return [], []

        async def _fake_meta(*_a: object, **_k: object) -> dict[str, object]:
            return {}

        monkeypatch.setattr(mod, "_run_plugins_for_file", _fake_plugins)
        monkeypatch.setattr(mod, "_load_l1_metadata", _fake_meta)
        (wire_worker / "app.py").write_text("x = 1\n")

        await reanalyze_file("p1", "app.py")

        assert seen == ["app.py:python"]
        # The filesystem inventory runs for parsed files too — one File node,
        # produced by the same scanner as for any other file.
        assert "p1::file/app.py" in _upserted_fqns(graph_stub)


class TestCascadeTargetsKeepTheirBindings:
    """An importer's nodes are re-created too — so they must be re-bound too.

    `_reanalyze_cascade_target` DETACH DELETEs the importer's Class/Function
    nodes and re-stores them, which severs their inbound APPLIES_TO/DOCUMENTS
    edges exactly as it does for the edited file. Rebinding only the edited
    file would quietly strip the bindings of every direct importer of a hot
    module, eroding them across the project between full analyses.
    """

    @pytest.mark.asyncio
    async def test_cascade_target_is_rebound(
        self, monkeypatch: pytest.MonkeyPatch, wire_worker: Path,
        graph_stub: _FakeGraphStub,
    ) -> None:
        from ai_council_plugins.context import AnalysisResult, NodeData
        from analysis_worker import reanalyze as mod

        rebinds: list[list[str]] = []

        async def _record_rebind(
            _stub: object, _pid: str, fqns: list[str],
        ) -> None:
            rebinds.append(fqns)

        async def _one_target(*_a: object, **_k: object) -> list[str]:
            return ["importer.py"]

        def _fake_hook_results(*_a: object, **_k: object) -> list[object]:
            return [AnalysisResult(
                layer="L3_metrics",
                language=Language.PYTHON,
                nodes=[NodeData(
                    fqn="p1::python_class/importer.Widget",
                    label="Class",
                    properties={"file_path": "importer.py"},
                )],
                edges=[],
            )]

        monkeypatch.setattr(mod, "_rebind_entities", _record_rebind)
        monkeypatch.setattr(mod, "_find_cascade_targets", _one_target)
        monkeypatch.setattr(mod, "_store_vector_results", AsyncMock(return_value=0))
        (wire_worker / "importer.py").write_text("import lib\n")

        pm = mod.create_plugin_manager()
        monkeypatch.setattr(pm.hook, "compute_metrics", _fake_hook_results)
        monkeypatch.setattr(pm.hook, "analyze_dependencies", _fake_hook_results)
        monkeypatch.setattr(mod, "create_plugin_manager", lambda: pm)

        await mod._reanalyze_cascade_target(
            cast("GraphServiceStub", graph_stub), "p1", wire_worker,
            wire_worker / "importer.py", Language.PYTHON, {},
        )

        assert rebinds, "cascade target was stored but never re-bound"
        assert "p1::python_class/importer.Widget" in rebinds[0]


def _upserted_functions(stub: _FakeGraphStub) -> set[str]:
    return {n.fqn for n in stub.upserted_nodes if n.label == "Function"}


async def _stored_l1_before(root: Path, language: Language) -> dict[str, Any]:
    """What the last full analysis stored: a real L1 run over the project before the new file."""
    rel, source = A_CALL[language]
    known = root / "known" / Path(rel).name
    known.parent.mkdir(parents=True)
    known.write_text(source, encoding="utf-8")
    layers = await run_analysis_collected(root, "p1", languages=[language.value], layers=["L1"])
    return layers["L1_structure"].metadata


class TestAFileTheFullAnalysisNeverSaw:
    """A file created after the last full analysis gets its classes and functions (2026-09-23).

    The hook re-analyses a file against the L1 metadata the last full analysis stored, and five of
    the nine languages' L3 find a file through that metadata's `file_fqns`. The edited file's run
    merged only `module_fqns` and `package_fqns` of its own L1, and the cascade none of it — so a
    file the full analysis never saw was looked up, not found, and skipped, after the cleanup had
    already removed what the graph held under its path. Found by a Java file that came back from
    this path with no function at all. Only graph-service is stood in for; the stored metadata is
    what a real full L1 run writes.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize("language", list(Language), ids=lambda language: language.value)
    async def test_the_edited_file(
        self, monkeypatch: pytest.MonkeyPatch, wire_worker: Path, graph_stub: _FakeGraphStub,
        language: Language,
    ) -> None:
        from analysis_worker import reanalyze as mod

        stored = await _stored_l1_before(wire_worker, language)
        monkeypatch.setattr(mod, "_load_l1_metadata", AsyncMock(side_effect=lambda *_a: dict(stored)))
        rel, source = A_CALL[language]
        (wire_worker / rel).parent.mkdir(parents=True, exist_ok=True)
        (wire_worker / rel).write_text(source, encoding="utf-8")

        await reanalyze_file("p1", f"known/{Path(rel).name}")
        assert len(_upserted_functions(graph_stub)) >= 2, "control: a file the full analysis saw"
        graph_stub.upserted_nodes.clear()

        await reanalyze_file("p1", rel)

        assert len(_upserted_functions(graph_stub)) >= 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("language", list(Language), ids=lambda language: language.value)
    async def test_an_importer_the_cascade_reaches(
        self, wire_worker: Path, graph_stub: _FakeGraphStub, language: Language,
    ) -> None:
        from analysis_worker import reanalyze as mod

        stored = await _stored_l1_before(wire_worker, language)
        rel, source = A_CALL[language]
        (wire_worker / rel).parent.mkdir(parents=True, exist_ok=True)
        (wire_worker / rel).write_text(source, encoding="utf-8")
        stub = cast("GraphServiceStub", graph_stub)

        await mod._reanalyze_cascade_target(
            stub, "p1", wire_worker, wire_worker / "known" / Path(rel).name, language, dict(stored),
        )
        assert len(_upserted_functions(graph_stub)) >= 2, "control: a file the full analysis saw"
        graph_stub.upserted_nodes.clear()

        await mod._reanalyze_cascade_target(stub, "p1", wire_worker, wire_worker / rel, language, dict(stored))

        assert len(_upserted_functions(graph_stub)) >= 2


class TestTheCascadeLeavesProjectAggregatesAlone:
    """M15 on the cascade path: an importer re-run alone must not rewrite a package's coupling.

    `_run_plugins_for_file` marks every context partial (`affected_scope`), and every L2 coupling
    emitter then emits no grouping node; `_reanalyze_cascade_target` did not, so each importer the
    cascade reached re-counted its package's coupling from that one file and stored the count over
    the full run's (measured 2026-09-23: a single-file L2 without a scope emits `PythonPackage`
    nodes with `afferent_coupling`, with a scope it emits none).
    """

    @pytest.mark.asyncio
    async def test_a_cascade_writes_no_package_aggregate(
        self, wire_worker: Path, graph_stub: _FakeGraphStub,
    ) -> None:
        from analysis_worker import reanalyze as mod

        for rel, text in {
            "pkg/__init__.py": "", "pkg/a.py": "def f():\n    return 1\n",
            "other/__init__.py": "", "other/c.py": "from pkg.a import f\n\ndef h():\n    return f()\n",
            "third/__init__.py": "", "third/d.py": "from pkg.a import f\n\ndef k():\n    return f()\n",
        }.items():
            (wire_worker / rel).parent.mkdir(parents=True, exist_ok=True)
            (wire_worker / rel).write_text(text)
        full = await run_analysis_collected(wire_worker, "p1", languages=["python"], layers=["L1", "L2"])
        pkg = next(n for n in full["L2_dependencies"].nodes if n.fqn.endswith("/pkg"))
        assert pkg.properties["afferent_coupling"] == 2, "control: the full run counts both importers"

        await mod._reanalyze_cascade_target(
            cast("GraphServiceStub", graph_stub), "p1", wire_worker, wire_worker / "other/c.py",
            Language.PYTHON, full["L1_structure"].metadata,
        )

        assert graph_stub.upserted_nodes, "control: the cascade stored the importer's own nodes"
        assert [
            n.fqn for n in graph_stub.upserted_nodes
            if "afferent_coupling" in n.properties  # type: ignore[attr-defined]
        ] == []


class TestRebindScope:
    """Directory nodes stay out of the rebind scope.

    They are never deleted by the incremental path, so their bindings survive
    an edit and there is nothing to restore — while every file in the project
    shares the same ancestor chain, so rebinding them would make concurrent
    per-file tasks contend for a write lock on the same few nodes.
    """

    def test_directories_are_excluded(self) -> None:
        from ai_council_plugins.context import NodeData
        from analysis_worker.reanalyze import _bindable_fqns

        nodes = [
            NodeData(fqn="p1::file/a/b.sh", label="File", properties={}),
            NodeData(fqn="p1::directory/a", label="Directory", properties={}),
            NodeData(fqn="p1::directory/.", label="Directory", properties={}),
            NodeData(fqn="p1::python_class/a.B", label="Class", properties={}),
        ]

        assert _bindable_fqns(nodes) == {
            "p1::file/a/b.sh", "p1::python_class/a.B",
        }


class TestTheEditHookWritesOneRowPerEntity:
    """The edit hook's write carries one row per entity, the layers' properties folded into it.

    The hook runs the file's inventory and four layers and used to send their rows one after another:
    a file came from the inventory and from L3, a directory from the inventory and from L1, a class
    and a function from L3 and from L6. One transaction folds them the same way (`SET n += …` in row
    order), so the graph lost nothing — but the store counted fewer nodes than were sent, and that
    count is the one signal of a sender colliding with itself (`graph_batch`): measured on the stand
    2026-10-06, the only node batch of five analyses that came back short was this hook's, 217/235.
    The fold is the full run's own (`storage.merge_layer_results`), so the two roads cannot drift.
    """

    @pytest.mark.asyncio
    async def test_an_edited_module_is_written_once_per_entity(
        self, wire_worker: Path, graph_stub: _FakeGraphStub,
    ) -> None:
        (wire_worker / "pkg").mkdir()
        (wire_worker / "pkg" / "__init__.py").write_text("")
        (wire_worker / "pkg" / "mod.py").write_text(
            "class Buffer:\n    def size(self) -> int:\n        return 1\n\n\ndef helper():\n    return Buffer()\n",
        )

        await reanalyze_file("p1", "pkg/mod.py")

        rows: dict[tuple[str, str], list[NodeRow]] = {}
        for row in graph_stub.upserted_nodes:
            rows.setdefault((row.label, row.fqn), []).append(row)
        assert [key for key, sent in rows.items() if len(sent) > 1] == []
        # Control: the rows the layers used to send apart arrive as one, with every layer's keys.
        [module_file] = rows[("File", "p1::file/pkg/mod.py")]
        assert {"extension", "effective_loc"} <= set(module_file.properties), "inventory and L3 both"
        [method] = rows[("Function", "p1::python_function/pkg.mod.Buffer.size")]
        assert {"call_coverage", "naming_style"} <= set(method.properties), "L3 and L6 both"
