"""A table that only test code declares is marked test code (ADR-204).

keycloak's test providers declare four tables — `Realm` and `UnlistedEntity` (entities without
`@Table`, which JPA names after the entity), `EXAMPLE_COMPANY` and `MIGRATION_TEST_ENTITY` — and
they sat in the graph beside the 75 production tables with nothing to tell them apart. The owner's
decision (2026-10-13): keep them, marked. The mark follows the rule `node_row` marks every other
node by (`ai_council_shared.testness`): a table is test code when EVERY file declaring it is.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

from ai_council_plugins.context import AnalysisContext, Language, NodeData
from ai_council_plugins.data_layer.plugin import DataLayerPlugin
from analysis_worker.storage import node_row

PROD = "model/jpa/src/main/java/org/keycloak/models/jpa/entities/RealmEntity.java"
FIXTURE = "quarkus/tests/integration/src/test-providers/java/com/acme/provider/legacy/jpa/entity/Realm.java"


def _write(project: Path, relpath: str, content: str) -> Path:
    path = project / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(content))
    return path


def _nodes(project: Path, files: list[Path], language: Language = Language.JAVA) -> list[NodeData]:
    result = DataLayerPlugin().analyze_data_layer(AnalysisContext(
        project_id="p", project_path=project, language=language, files=files,
        previous_results={},
    ))
    assert result is not None
    return result.nodes


def _entity(package: str, head: str, cls: str) -> str:
    return f"""\
        package {package};
        {head}
        public class {cls} {{
            @Id
            @Column(name="ID")
            private String id;
        }}
    """


def _table(nodes: list[NodeData], name: str) -> NodeData:
    return next(n for n in nodes if n.label == "Table" and n.properties["name"] == name)


class TestTheMark:
    def test_a_fixture_table_is_marked_and_a_production_one_is_not(self, tmp_path: Path) -> None:
        nodes = _nodes(tmp_path, [
            _write(tmp_path, PROD, _entity("org.keycloak.models.jpa.entities",
                                           '@Table(name="REALM")\n@Entity', "RealmEntity")),
            _write(tmp_path, FIXTURE, _entity("com.acme.provider.legacy.jpa.entity",
                                              "@Entity", "Realm")),
        ])
        fixture, production = _table(nodes, "Realm"), _table(nodes, "REALM")
        assert fixture.properties["is_test"] is True
        assert fixture.properties["source_path"] == FIXTURE
        assert production.properties["is_test"] is None, (
            "None, not a missing key: the writer removes a mark an earlier analysis stored"
        )
        assert production.properties["source_path"] == PROD
        columns = {n.fqn: n for n in nodes if n.label == "Column"}
        assert columns["p::column/Realm.ID"].properties["is_test"] is True
        assert columns["p::column/REALM.ID"].properties["is_test"] is None

    def test_a_table_production_code_also_declares_is_production(self, tmp_path: Path) -> None:
        nodes = _nodes(tmp_path, [
            _write(tmp_path, FIXTURE, _entity("com.acme.fixture", '@Table(name="REALM")\n@Entity',
                                              "FixtureRealm")),
            _write(tmp_path, PROD, _entity("org.keycloak.models.jpa.entities",
                                           '@Table(name="REALM")\n@Entity', "RealmEntity")),
        ])
        realm = _table(nodes, "REALM")
        assert realm.properties["is_test"] is None
        assert realm.properties["class_name"] == "RealmEntity", "the production class represents it"

    def test_a_ddl_table_under_a_test_directory_is_marked(self, tmp_path: Path) -> None:
        _write(tmp_path, "src/test/resources/schema.sql", "CREATE TABLE fixture_rows (id INT PRIMARY KEY);\n")
        _write(tmp_path, "db/schema.sql", "CREATE TABLE orders (id INT PRIMARY KEY);\n")
        nodes = _nodes(tmp_path, [])
        assert _table(nodes, "fixture_rows").properties["is_test"] is True
        assert _table(nodes, "orders").properties["is_test"] is None


class TestTheMarkReachesTheGraphRow:
    def test_the_written_row_carries_the_mark_and_clears_a_stale_one(self, tmp_path: Path) -> None:
        nodes = _nodes(tmp_path, [
            _write(tmp_path, PROD, _entity("org.keycloak.models.jpa.entities",
                                           '@Table(name="REALM")\n@Entity', "RealmEntity")),
            _write(tmp_path, FIXTURE, _entity("com.acme.provider.legacy.jpa.entity",
                                              "@Entity", "Realm")),
        ])
        fixture = node_row(_table(nodes, "Realm"), "p")
        production = node_row(_table(nodes, "REALM"), "p")
        assert fixture.properties["is_test"] == "true"
        assert "is_test" not in production.properties
        assert "is_test" in production.absent_properties, (
            "a table that stopped being test-only must lose the mark an earlier run stored"
        )


class TestEveryParserNamesTheFileItRead:
    def test_every_table_of_every_reference_project_carries_its_source(self) -> None:
        root = Path(__file__).resolve().parents[2] / "reference" / "projects"
        orms: set[str] = set()
        missing: list[str] = []
        for project in sorted(p for p in root.iterdir() if p.is_dir()):
            files = [f for f in project.rglob("*") if f.is_file()]
            for language in (Language.PYTHON, Language.PHP, Language.TYPESCRIPT,
                             Language.CSHARP, Language.JAVA, Language.KOTLIN):
                for node in _nodes(project, files, language):
                    if node.label != "Table":
                        continue
                    orms.add(str(node.properties["orm"]))
                    path = str(node.properties.get("source_path") or "")
                    if not path or not (project / path).is_file():
                        missing.append(f"{project.name}:{node.properties['name']} -> {path!r}")
        # Anti-vacuum: the reference projects exercise these parsers; a parser that stops
        # producing tables here must fail this, not pass it by having nothing to check.
        assert {"jpa", "sqlalchemy", "doctrine", "entityframework", "prisma"} <= orms, orms
        assert missing == []
