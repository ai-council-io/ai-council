"""`search_code` marks a row that is test code and hides nothing (ADR-204, owner's decision).

keycloak's test providers declare tables (`Realm`, `UnlistedEntity`, …) that sat in a
`label="Table"` search beside the production ones with nothing to tell them apart. The mark is
the graph's on the lexical path; the semantic path has no mark in its vectors, so its rows are
judged by the rule the graph is marked by (`is_test_node`) on the row's own path and FQN.
"""

from __future__ import annotations

from mcp_server.tools.formatters import format_search


def _lexical(**row: object) -> str:
    base = {"fqn": "p::table/Realm", "name": "Realm", "node_type": "Table"}
    return format_search({"results": [{**base, **row}], "query": "", "total": 1})


class TestTheLexicalPath:
    def test_a_marked_row_says_so(self) -> None:
        assert 'test="true"' in _lexical(is_test=True)

    def test_a_production_row_and_an_unmarked_row_say_nothing(self) -> None:
        assert "test=" not in _lexical(is_test=False)
        assert "test=" not in _lexical(is_test=None)
        assert "test=" not in _lexical()


class TestTheSemanticPath:
    def _semantic(self, fqn: str, path: str) -> str:
        return format_search({
            "results": [{"fqn": fqn, "score": 0.9, "collection": "code_elements",
                         "file_path": path, "text": "class X"}],
            "query": "x", "total": 1,
        }, semantic=True)

    def test_a_row_in_test_code_says_so(self) -> None:
        out = self._semantic(
            "p::java_class/com.acme.provider.legacy.jpa.entity.Realm",
            "quarkus/tests/integration/src/test-providers/java/com/acme/Realm.java",
        )
        assert 'test="true"' in out

    def test_a_production_row_says_nothing(self) -> None:
        out = self._semantic(
            "p::java_class/org.keycloak.models.jpa.entities.RealmEntity",
            "model/jpa/src/main/java/org/keycloak/models/jpa/entities/RealmEntity.java",
        )
        assert "test=" not in out
