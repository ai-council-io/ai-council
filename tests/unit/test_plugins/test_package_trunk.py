"""The package trunk: the prefix every production package of a project hangs from.

Measured on Keycloak, 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 5):
L4 took the shallowest package as the root — `min(..., key=depth)`, ties by iteration order — and
got `com`, the parent of a TEST provider (`com.acme`), over `org`, the parent of 1 100 production
packages. One architecture group, named "acme". L7 named every subsystem by the first segment of
its members: `org`, `org-1` … `org-10`; ai_council's `ai-council` … `ai-council-13`.

Both need the same thing first: where the project's own code starts. Java writes every prefix
(`org`, `org.springframework`, …) as a package node, and those empty ancestors must not compete
with the children below them.
"""

from __future__ import annotations

from ai_council_plugins.package_trunk import package_trunks, split_at_trunk


def _keycloak_like() -> list[str]:
    modules = ("models", "services", "protocol", "storage", "authentication", "saml", "scim")
    names = ["org", "org.keycloak"]
    names += [f"org.keycloak.{m}" for m in modules]
    names += [f"org.keycloak.{m}.sub{i}" for m in modules for i in range(12)]
    names += ["org.jvnet", "org.jvnet.hudson"]  # vendored, outside the project's own code
    return names


def test_the_trunk_is_where_no_single_child_holds_the_subtree() -> None:
    assert package_trunks(_keycloak_like()) == ["org.keycloak"]


def test_empty_ancestors_do_not_compete_with_their_children() -> None:
    """petclinic: `org`, `org.springframework`, `org.springframework.samples` are package nodes."""
    names = [
        "org", "org.springframework", "org.springframework.samples",
        "org.springframework.samples.petclinic",
        *(f"org.springframework.samples.petclinic.{m}" for m in ("owner", "vet", "visit", "system", "model")),
    ]

    assert package_trunks(names) == ["org.springframework.samples.petclinic"]


def test_two_comparable_roots_each_keep_their_own_trunk() -> None:
    names = [f"auth.{m}" for m in ("api", "core", "db")] + [f"billing.{m}" for m in ("api", "core", "db")]

    assert package_trunks(names) == ["auth", "billing"]


def test_a_root_too_small_to_matter_has_no_trunk() -> None:
    """Below a tenth of the packages a root is vendored or incidental code, not a trunk."""
    names = [f"app.{m}.x{i}" for m in ("a", "b", "c") for i in range(10)] + [f"lib.{m}" for m in ("a", "b")]

    assert package_trunks(names) == ["app"]


def test_a_single_package_is_its_own_trunk() -> None:
    assert package_trunks(["root"]) == ["root"]
    assert package_trunks([]) == []


def test_split_at_trunk_gives_the_path_below_it() -> None:
    trunks = ["org.keycloak"]

    assert split_at_trunk("org.keycloak.protocol.saml", trunks) == ("org.keycloak", ["protocol", "saml"])
    assert split_at_trunk("org.keycloak", trunks) == ("org.keycloak", [])
    assert split_at_trunk("org", trunks) == ("org.keycloak", []), "an ancestor of the trunk is the trunk's level"
    assert split_at_trunk("org.jvnet.hudson", trunks) == (None, ["org", "jvnet", "hudson"])
