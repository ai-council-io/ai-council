"""The open env manifest covers what the open compose files need — derived, never listed.

The population is every ``infrastructure/docker-compose*.yml``; the manifest is
``infrastructure/env-manifest.json`` alone, and the template ``infrastructure/.env.example``. A
build that ships more compose files holds the same rules (``env_manifest_rules``) over its whole
set and the manifest it merges.

* every ``${VAR}`` WITHOUT a default in an open compose file is an entry of the open manifest;
* every guard volume of the open manifest is declared by an open compose file — a rename would
  otherwise turn the guard into "volume absent" and let the tool generate a password for a store
  that exists;
* every ``replace_default`` entry has a compose default wherever it is used;
* an unguarded secret that ``postgres/bootstrap.sh`` handles is one bootstrap re-applies on every
  run (``ALTER ROLE ... PASSWORD``) — the only reason it may be generated for an existing store;
* every entry is named in the open template, and every generator exists in the tool.

What this gate does NOT check: that every entry of the open manifest is READ by an open compose
file — an entry only another build's compose file reads passes here.
"""

from __future__ import annotations

from pathlib import Path

from tests.unit.test_distribution.env_manifest_rules import (
    BOOTSTRAP,
    NO_DEFAULT,
    OPEN_MANIFEST,
    OPEN_TEMPLATE,
    REPO,
    manifest_variables,
    replace_default_problems,
    required_without_default,
    scanner_disagreement,
    stale_guard_volumes,
    template_gaps,
    tool,
    unapplied_bootstrap_passwords,
    undeclared_variables,
    unknown_generators,
)


def _open_compose_files() -> list[Path]:
    return sorted((REPO / "infrastructure").glob("docker-compose*.yml"))


# --------------------------------------------------------------------- the instrument


def test_the_open_compose_files_are_found() -> None:
    names = [path.name for path in _open_compose_files()]
    assert "docker-compose.yml" in names, f"the open stack's compose file is not where this gate looks: {names}"


def test_the_extractor_finds_a_planted_variable_and_ignores_escaped_and_commented_ones() -> None:
    planted = """\
services:
  planted:
    image: planted:latest
    environment:
      A: ${AIC_PLANTED_VAR}
      B: $${AIC_X}
      # C: ${AIC_Y}
      D: value  # ${AIC_Z}
      E: ${AIC_DEFAULTED:-fallback}
      F: "inside quotes #is not a comment ${AIC_QUOTED}"
    command:
      - |
        # a shell comment inside a block scalar: compose interpolates it
        echo ${AIC_IN_BLOCK}
"""
    found = tool().compose_references(planted)
    required = {r.name for r in found if not r.nested and r.modifier in NO_DEFAULT}
    named = {r.name for r in found}

    assert required == {"AIC_PLANTED_VAR", "AIC_QUOTED", "AIC_IN_BLOCK"}
    assert "AIC_DEFAULTED" in named and "AIC_DEFAULTED" not in required
    assert not named & {"AIC_X", "AIC_Y", "AIC_Z"}


def test_the_line_scanner_agrees_with_a_yaml_parser_on_every_open_compose_file() -> None:
    disagreements = [problem for path in _open_compose_files() if (problem := scanner_disagreement(path))]
    assert not disagreements, "\n".join(disagreements)


# -------------------------------------------------------------------------- coverage


def test_every_variable_without_a_default_is_in_the_open_manifest() -> None:
    population = required_without_default(_open_compose_files())
    print("variables without a default in the open compose files:")
    for name in sorted(population):
        print(f"  {name}: {', '.join(sorted(population[name]))}")

    assert population, "no variable without a default found — the extractor is blind"
    undeclared = undeclared_variables(population, manifest_variables(OPEN_MANIFEST))
    assert not undeclared, (
        "open compose files use variables with no default that infrastructure/env-manifest.json "
        "does not declare, so no deploy path would ever write them: " + ", ".join(undeclared)
    )


def test_a_planted_variable_without_a_default_is_named(tmp_path: Path) -> None:
    planted = tmp_path / "docker-compose.planted.yml"
    planted.write_text("services:\n  planted:\n    image: x\n    environment:\n      A: ${AIC_PLANTED_VAR}\n")
    population = required_without_default([*_open_compose_files(), planted])

    assert undeclared_variables(population, manifest_variables(OPEN_MANIFEST)) == [
        "AIC_PLANTED_VAR (docker-compose.planted.yml)"
    ]


def test_every_open_guard_volume_is_declared_by_an_open_compose_file() -> None:
    stale = stale_guard_volumes(_open_compose_files(), manifest_variables(OPEN_MANIFEST))
    assert not stale, (
        f"guard volumes no open compose file declares (renamed?): {stale} — the tool would find "
        "them absent and generate a secret for a store that exists"
    )


def test_a_guard_volume_no_compose_file_declares_is_named(tmp_path: Path) -> None:
    planted = {"name": "AIC_PLANTED", "kind": "secret", "guard_volume": "planted-data"}
    variables = [*manifest_variables(OPEN_MANIFEST), planted]
    assert stale_guard_volumes(_open_compose_files(), variables) == {"AIC_PLANTED": "planted-data"}


def test_every_replace_default_entry_has_a_compose_default_wherever_it_is_used() -> None:
    problems = replace_default_problems(_open_compose_files(), manifest_variables(OPEN_MANIFEST))
    assert not problems, "; ".join(problems) + " — an existing store would stop the deploy instead"


def test_an_unguarded_database_password_is_re_applied_by_bootstrap_on_every_run() -> None:
    unapplied = unapplied_bootstrap_passwords(BOOTSTRAP.read_text("utf-8"), manifest_variables(OPEN_MANIFEST))
    assert not unapplied, (
        f"{unapplied} have no guard volume, but bootstrap.sh does not re-apply them with an "
        "unconditional `ALTER ROLE <role> WITH LOGIN PASSWORD '${NAME}';` — a new value would "
        "lock their service out of an existing postgres-data. Restore the statement or give the "
        "entry guard_volume postgres-data."
    )


# -------------------------------------------------------------- template and generators


def test_every_open_manifest_entry_is_named_in_the_open_template() -> None:
    gaps = template_gaps(OPEN_TEMPLATE, manifest_variables(OPEN_MANIFEST))
    assert not gaps, f"{OPEN_TEMPLATE.relative_to(REPO)}: " + "; ".join(gaps)


def test_the_open_manifest_loads_and_every_generator_it_names_exists_in_the_tool() -> None:
    variables = manifest_variables(OPEN_MANIFEST)
    assert [entry.name for entry in tool().load_manifest(OPEN_MANIFEST)] == [v["name"] for v in variables]
    assert not unknown_generators(variables), f"unknown generators: {unknown_generators(variables)}"



def test_a_planted_gap_in_each_rule_is_named(tmp_path: Path) -> None:
    """Control: each rule above answers on an input where it must find something."""
    template = tmp_path / ".env.example"
    template.write_text("AIC_ACTIVE=\n# AIC_COMMENTED=\nAIC_OBSOLETE=\n", encoding="utf-8")
    assert template_gaps(
        template,
        [
            {"name": "AIC_ACTIVE", "kind": "secret"},
            {"name": "AIC_COMMENTED", "kind": "required"},
            {"name": "AIC_MISSING", "kind": "required"},
            {"name": "AIC_OBSOLETE", "kind": "obsolete"},
        ],
    ) == ["does not name AIC_MISSING", "obsolete AIC_OBSOLETE must appear only commented out"]

    compose = tmp_path / "docker-compose.planted.yml"
    compose.write_text(
        "services:\n  a:\n    image: x\n    environment:\n      P: ${AIC_KEPT:?set it}\n", encoding="utf-8"
    )
    assert replace_default_problems([compose], [{"name": "AIC_KEPT", "kind": "secret", "replace_default": True}]) == [
        "AIC_KEPT is marked replace_default, but these references have no default to keep: "
        "['docker-compose.planted.yml (:?)']"
    ]

    bootstrap = (
        "psql <<SQL\nDO $$\nALTER ROLE a WITH LOGIN PASSWORD '${AIC_ONCE}';\n$$;\n"
        "ALTER ROLE b WITH LOGIN PASSWORD '${AIC_ALWAYS}';\nSQL\n"
    )
    assert unapplied_bootstrap_passwords(
        bootstrap, [{"name": "AIC_ONCE", "kind": "secret"}, {"name": "AIC_ALWAYS", "kind": "secret"}]
    ) == ["AIC_ONCE"]

    assert unknown_generators([{"name": "AIC_G", "kind": "secret", "generator": "no_such_generator"}]) == [
        "no_such_generator"
    ]
