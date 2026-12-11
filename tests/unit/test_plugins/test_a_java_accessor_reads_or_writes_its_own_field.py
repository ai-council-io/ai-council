"""A Java accessor reads or writes a field of its own class — a `get` name and a short body are not enough.

`is_get_set_accessor` judged by name and size: `get*`/`set*`, one path, at most three lines. Once a
declaration stopped counting the `@Override` above it, every SPI factory's
`@Override public String getId() { return "password"; }` passed that test, and Lanza-Marinescu read
the factories as data classes: on Keycloak 97 factories, SPIs and providers among 813 data classes,
against 1 of 558 while the annotation line was still (by accident) making those getters four lines.

A getter that returns a constant exposes no data; one that returns `this.name` does. The fixture
runs the REAL L1-L3 and L8: an annotated DTO must stay a data class (its getters return its
fields), a factory whose getters return literals and static constants must not.
"""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.context import AnalysisResult, Language
from ai_council_plugins.runner import run_analysis

_FACTORY = """package app;
public class PasswordFormFactory {
    public static final String PROVIDER_ID = "password-form";
    @Override
    public String getId() {
        return PROVIDER_ID;
    }
    @Override
    public String getDisplayType() {
        return "Password Form";
    }
    @Override
    public String getHelpText() {
        return "Validates a password";
    }
    @Override
    public String getReferenceCategory() {
        return "password";
    }
    @Override
    public boolean isConfigurable() {
        return false;
    }
}
"""

_DTO = """package app;
public class ConsentRepresentation {
    private String id;
    private String name;
    private String scope;
    private long createdDate;
    @JsonProperty("id")
    public String getId() {
        return id;
    }
    @JsonProperty("id")
    public void setId(String id) {
        this.id = id;
    }
    @JsonProperty("name")
    public String getName() {
        return this.name;
    }
    @JsonProperty("name")
    public void setName(String name) {
        this.name = name;
    }
    @JsonProperty("scope")
    public String getScope() {
        return scope;
    }
    @JsonProperty("scope")
    public void setScope(String scope) {
        this.scope = scope;
    }
    @JsonProperty("createdDate")
    public long getCreatedDate() {
        return createdDate;
    }
    @JsonProperty("createdDate")
    public void setCreatedDate(long createdDate) {
        this.createdDate = createdDate;
    }
}
"""


def _analyse(tmp_path: Path) -> dict[str, AnalysisResult]:
    for name, text in {"PasswordFormFactory.java": _FACTORY, "ConsentRepresentation.java": _DTO}.items():
        path = tmp_path / "src/app" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return run_analysis(tmp_path, "p", [Language.JAVA], layers=["L1", "L2", "L3", "L8"])


def _accessors(result: dict[str, AnalysisResult], cls: str) -> set[str]:
    return {
        n.properties["name"] for n in result["L3_metrics"].nodes
        if n.label == "Function" and n.fqn.startswith(f"p::java_function/app.{cls}.")
        and n.properties.get("is_accessor")
    }


def _data_classes(result: dict[str, AnalysisResult]) -> set[str]:
    smells = {n.fqn for n in result["L8_smells"].nodes if n.properties.get("smell_type") == "data_class"}
    return {
        e.target_fqn.rsplit(".", 1)[-1] for e in result["L8_smells"].edges
        if e.edge_type == "DETECTED_IN" and e.source_fqn in smells
    }


def test_a_getter_returning_a_constant_is_not_an_accessor(tmp_path: Path) -> None:
    assert _accessors(_analyse(tmp_path), "PasswordFormFactory") == set()


def test_getters_and_setters_of_the_class_s_own_fields_are_accessors(tmp_path: Path) -> None:
    """Both spellings: the bare field and `this.field`, read and written."""
    assert _accessors(_analyse(tmp_path), "ConsentRepresentation") == {
        "getId", "setId", "getName", "setName", "getScope", "setScope",
        "getCreatedDate", "setCreatedDate",
    }


def test_the_dto_is_a_data_class_and_the_factory_is_not(tmp_path: Path) -> None:
    assert _data_classes(_analyse(tmp_path)) == {"ConsentRepresentation"}
