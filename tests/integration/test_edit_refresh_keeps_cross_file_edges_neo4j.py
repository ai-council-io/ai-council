"""A queued structural refresh preserves unchanged L3 relationships and replaces obsolete ones."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from ai_council_shared.analysis_contract import LayeredAnalysisInput
from analysis_worker import core
from analysis_worker.hot import run_hot_analysis
from neo4j import AsyncDriver, AsyncGraphDatabase
from temporalio.testing import ActivityEnvironment

from tests.graph_service_process import GraphServiceProcess

pytestmark = pytest.mark.integration
PID = "9b0a1f4a-9ab1-4f4a-8e95-7fae6fd9ab37"
OUTBOUND = ("example.Caller.check", "CALLS", "example.Target.remote")
INBOUND = ("example.Target.inbound", "CALLS", "example.Caller.local")
LOCAL = ("example.Caller.check", "CALLS", "example.Caller.local")
EXTENDS = ("example.Caller", "INHERITS", "example.Target")
IMPLEMENTS = ("example.Caller", "IMPLEMENTS", "example.Contract")
USES_TYPE = ("consumer.process", "USES_TYPE", "model.Payload")
EXPECTED = {OUTBOUND, INBOUND, LOCAL, EXTENDS, IMPLEMENTS, USES_TYPE}


async def _relationships(driver: AsyncDriver) -> set[tuple[str, str, str]]:
    result = await driver.execute_query(
        """
        MATCH (source:Entity {project_id: $pid})-[r:CALLS|INHERITS|IMPLEMENTS|USES_TYPE]->(target:Entity)
        RETURN source.fqn AS source, type(r) AS kind, target.fqn AS target
        """,
        pid=PID,
    )
    return {(r["source"].rsplit("/", 1)[-1], r["kind"], r["target"].rsplit("/", 1)[-1])
            for r in result.records}


async def _refresh(root: Path, job: str) -> None:
    result = await ActivityEnvironment().run(run_hot_analysis, LayeredAnalysisInput(
        project_path=str(root), project_id=PID, languages=["java", "python"], job_id=job, vectorize=False,
    ))
    assert "L3_metrics" in result["layers_completed"]
    assert not result["errors"], result["errors"]


async def test_an_edit_reconciles_both_directions_in_neo4j(neo4j_container, tmp_path, monkeypatch) -> None:
    root = tmp_path / "example"
    root.mkdir()
    caller = root / "Caller.java"
    original = """package example;
class Caller extends Target implements Contract {
    int local() { return 1; }
    int check(Target target) { return local() + target.remote(); }
}
"""
    caller.write_text(original)
    (root / "Target.java").write_text("""package example;
interface Contract {}
class Target {
    int remote() { return 1; }
    int inbound(Caller caller) { return caller.local(); }
}
""")
    (tmp_path / "model.py").write_text("class Payload:\n    pass\n")
    consumer = tmp_path / "consumer.py"
    consumer.write_text("from model import Payload\n\ndef process(payload: Payload):\n    return payload\n")

    uri = neo4j_container.get_connection_url()
    monkeypatch.setattr(core, "_register_native_source_best_effort", AsyncMock())
    with GraphServiceProcess(neo4j_url=uri) as graph:
        monkeypatch.setattr(core.settings, "graph_service_host", graph.address)
        async with AsyncGraphDatabase.driver(uri, auth=("neo4j", "password")) as driver:
            await _refresh(tmp_path, "initial")
            assert await _relationships(driver) == EXPECTED

            caller.write_text(original.replace("return 1", "return 2"))
            await _refresh(tmp_path, "body-edit")
            assert await _relationships(driver) == EXPECTED

            caller.write_text(original.replace(" + target.remote()", "").replace(" implements Contract", ""))
            await _refresh(tmp_path, "remove-call-and-interface")
            assert await _relationships(driver) == {LOCAL, INBOUND, EXTENDS, USES_TYPE}

            caller.unlink()
            await _refresh(tmp_path, "remove-file")
            assert await _relationships(driver) == {USES_TYPE}

            consumer.write_text("def process(payload):\n    return payload\n")
            await _refresh(tmp_path, "remove-type-reference")
            assert await _relationships(driver) == set()
