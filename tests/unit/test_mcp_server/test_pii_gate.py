"""Automated PII gate for mcp-server tool fingerprint extractors.

Invariants enforced:

1. Every tool name registered with FastMCP (via ``@mcp.tool()``) must have
   an entry in :data:`mcp_server.telemetry.fingerprints.REGISTRY`.
2. No extractor may leak raw input strings (queries, paths, secret content)
   into its output dict. We probe each registered extractor with a
   synthetic args dict containing obvious markers and assert membership.
"""
from __future__ import annotations

import os

from tests.unit.test_mcp_server.mcp_roster import full_roster

# Make sure tool modules are importable without triggering a real API client.
os.environ.setdefault("AI_COUNCIL_API_TOKEN", "")


def test_every_registered_tool_has_a_fingerprint_extractor():
    from mcp_server.telemetry.fingerprints import REGISTRY

    all_tool_names = set(full_roster().names)
    registered = set(REGISTRY.tool_names())

    missing = all_tool_names - registered
    assert not missing, (
        f"tools without a fingerprint extractor: {sorted(missing)}"
    )


def test_the_gate_covers_tools_the_dev_profile_hides():
    """The discriminating assertion: this gate is not scoped by a usability profile.

    Derived from the profile config, never listed — the tools `dev` excludes are a
    product decision that moves, and a hardcoded copy here would silently stop
    discriminating the day it drifted.

    Without this, the gate happily walks 51 of 57 and reports success: every tool it
    can see has an extractor, and the six it cannot see are exactly the ones nobody
    checked.
    """
    from ai_council_shared.tools.profiles import load_profiles
    from mcp_server.telemetry.fingerprints import REGISTRY

    registry = load_profiles()
    roster = set(full_roster().names)
    visible_in_dev = set(registry.resolve_tools_for_profile("dev"))
    hidden = roster - visible_in_dev

    assert hidden, (
        "no tool is excluded from the `dev` profile, so this assertion cannot "
        "discriminate — check the profile config rather than deleting the test"
    )
    # The property: a tool the agent never sees is still covered by the privacy
    # gate. Measured 2026-09-01 — 6 such tools, all with extractors, so the hole
    # this closes was LATENT and not leaking.
    unchecked = hidden - set(REGISTRY.tool_names())
    assert not unchecked, (
        f"{sorted(unchecked)} are hidden from the `dev` profile AND have no "
        "fingerprint extractor — they still run and still emit telemetry"
    )


def test_the_roster_contains_every_tool_the_config_declares():
    """Catches the OTHER half: a roster short by a tool nobody imported.

    `switch_mode` is registered by `main()`, not by importing `server`, so a probe
    without the pkgutil sweep returns 56 instead of 57 — and every other assertion
    here still passes, because the tool it lost happens to have an extractor. The
    population floor cannot see it either; 56 clears any floor 57 clears.

    The declared inventory is the profile config, which lists every tool including
    the Meta ones no profile filters. Comparing against it is what makes "the probe
    imported everything" a checked property rather than a hope.
    """
    from mcp_server.extension import marker_registry

    declared = set(marker_registry().resolve_tools_for_profile("all"))
    roster = set(full_roster().names)

    assert declared, "the profile config declares no tools — it is not being read"
    missing = declared - roster
    assert not missing, (
        f"{sorted(missing)} are declared in mcp_tool_profiles.yml or by the build's "
        "extension and absent from the roster probe — the probe is not importing every tool module"
    )


def test_every_registered_tool_is_declared_with_its_markers():
    """The reverse half: a tool registered with no markers escapes every profile and every mode.

    `apply_profile` keeps a tool the markers do not name ("not in YAML → keep"), a session view
    shows it in every mode — `review`, which hides the writers, included — and the contract pass
    never hints it read-only. An extension's tool is declared by `McpExtension.tool_markers`, an
    open one in `mcp_tool_profiles.yml`; both arrive through `mcp_server.extension.marker_registry`.
    """
    from mcp_server.extension import marker_registry

    undeclared = set(full_roster().names) - set(marker_registry().tool_markers)
    assert not undeclared, (
        f"{sorted(undeclared)} are registered and carry no markers — declare them in "
        "mcp_tool_profiles.yml, or in McpExtension.tool_markers for a tool the build's extension brings"
    )


def test_every_argument_an_extractor_reads_is_one_its_tool_declares():
    """An extractor reading a parameter the tool does not have reports `false` for ever.

    Measured 2026-09-22: `review_local_changes` traded `repo_id` for `repo`, and its
    extractor kept reading `repo_id` — so `repo_provided` could never move, and a
    counter that cannot move reads exactly like "nobody names the repository". Every
    other gate here stayed green: the tool HAD an extractor, and the extractor leaked
    nothing.

    Both sides are derived: the reads from each extractor's own AST (following the
    module's helpers it hands `args` to), the parameters from the full roster.

    What this does NOT see: a key built at runtime (`args.get(name)` over a variable)
    and a read inside a helper that is not a module-level function of `fingerprints`.
    Both are absent today — measured by the same walk — and both would make this gate
    under-report, never over-report.
    """
    import ast
    import inspect

    from mcp_server.telemetry import fingerprints

    module = ast.parse(inspect.getsource(fingerprints))
    functions = {
        node.name: node for node in module.body if isinstance(node, ast.FunctionDef)
    }

    def reads(name: str, param: str, seen: set[tuple[str, str]]) -> set[str]:
        if (name, param) in seen:
            return set()
        seen.add((name, param))
        found: set[str] = set()
        for node in ast.walk(functions[name]):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == param
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
            ):
                found.add(str(node.args[0].value))
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == param
                and isinstance(node.slice, ast.Constant)
            ):
                found.add(str(node.slice.value))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in functions
            ):
                callee = functions[node.func.id].args.args
                for position, argument in enumerate(node.args):
                    if (
                        isinstance(argument, ast.Name)
                        and argument.id == param
                        and position < len(callee)
                    ):
                        found |= reads(node.func.id, callee[position].arg, seen)
        return found

    declared = full_roster().parameters
    walked = 0
    phantom: dict[str, list[str]] = {}
    for tool, extractor in fingerprints._EXTRACTORS.items():  # noqa: SLF001
        node = functions.get(extractor.__name__)
        assert node is not None and node.args.args, (
            f"{tool}'s extractor {extractor.__name__} is not a module-level function "
            "taking the arguments — this gate cannot read it"
        )
        walked += 1
        extra = reads(node.name, node.args.args[0].arg, set()) - set(declared.get(tool, []))
        if extra:
            phantom[tool] = sorted(extra)

    # The floor: a walk that found nothing to check passes over nothing.
    assert walked >= 50, f"only {walked} extractors were walked"
    assert not phantom, (
        f"extractors read arguments their tools do not declare: {phantom} — each such "
        "field is a constant, and a constant in telemetry reads as a finding"
    )


def test_extractors_do_not_leak_raw_strings():
    from mcp_server.telemetry.fingerprints import REGISTRY

    secret_markers = [
        "SECRET_QUERY_STRING",
        "/etc/passwd",
        "DROP TABLE users",
        "very-long-user-prompt-content-should-not-leak",
        "$ENV{PATH}",
    ]
    synthetic_args = {
        "query": secret_markers[0],
        "pattern": secret_markers[0],
        "case": secret_markers[0],
        "glob": secret_markers[1],
        "fqn": secret_markers[0],
        "path": secret_markers[1],
        "sql": secret_markers[2],
        "content": secret_markers[3],
        "question": secret_markers[3],
        "title": secret_markers[3],
        "description": secret_markers[3],
        "name": secret_markers[3],
        "merged_content": secret_markers[3],
        "focus": secret_markers[4],
        "convention_fqn": secret_markers[0],
        "target_fqn": secret_markers[0],
        "source_fqns": secret_markers[0],
        "start_fqn": secret_markers[0],
        "project": "SECRET_PROJECT_NAME",
        "job_id": "SECRET_JOB_ID",
        "binding_conditions": secret_markers[2],
        "affected_patterns": [secret_markers[0]],
        "tags": [secret_markers[0]],
        "layers": [secret_markers[0]],
    }

    for tool_name in REGISTRY.tool_names():
        extractor = REGISTRY.get(tool_name)
        fp = extractor.extract(synthetic_args)
        assert isinstance(fp, dict), f"{tool_name} extractor returned non-dict"
        for key, value in fp.items():
            sval = str(value)
            for marker in secret_markers:
                assert marker not in sval, (
                    f"tool '{tool_name}' leaked '{marker}' via '{key}={sval}'"
                )
            # Also forbid leaking the secret project/job strings.
            assert "SECRET_PROJECT_NAME" not in sval, (
                f"tool '{tool_name}' leaked project name via '{key}'"
            )
            assert "SECRET_JOB_ID" not in sval, (
                f"tool '{tool_name}' leaked job id via '{key}'"
            )


class TestNoToolCanCarryABranchNameAtAll:
    """A branch name is not safe telemetry (ADR-061), and since 2026-08-26 it cannot
    arrive: no MCP tool accepts one.

    This replaces a weaker gate. The old one walked four named tools and asserted the
    name did not reach the fingerprint while `branch_provided` did — a discipline about
    EXTRACTORS, which has to be re-applied by every author of every new tool. Removing
    the argument makes the same guarantee structural: there is no field to leak, on any
    tool, including tools nobody has written yet.

    The roster is derived from the live registry rather than listed, because the author
    who adds a branch argument back is the author who would forget to add it to a list.
    """

    def test_no_registered_tool_accepts_a_branch_argument(self) -> None:
        # Read from the full roster, not an in-process import: this walked the
        # profile-filtered 51 and so could not see a `branch` argument on any of
        # the six tools the `dev` profile hides.
        offenders = full_roster().accepting("branch")

        assert offenders == [], (
            f"{offenders} accept a `branch` argument. A branch name carries ticket ids "
            "and people's names, and a branch STATED rather than measured was wrong "
            "nine times in ten. The tree is the only source; widen a read with "
            "`all_branches` instead."
        )

    def test_a_branch_name_passed_anyway_still_does_not_reach_telemetry(self) -> None:
        """The control, and the reason this class did not simply disappear.

        The structural guarantee above is about the tool's declared surface. The
        extractors receive whatever the caller sent, and nothing stops a future caller
        — or a future transport — from putting a `branch` key in the payload. The old
        property is therefore still worth holding for the tools that used to have it.
        """
        from mcp_server.telemetry.fingerprints import REGISTRY

        secret = "feat/ACME-4412-bigcorp-migration"
        for tool in (
            "list_knowledge",
            "brief_me_on",
            "check_conventions_before_editing",
            "store_knowledge",
        ):
            fp = REGISTRY.get(tool).extract({"branch": secret, "repo": "r1"})
            assert secret not in str(fp), (
                f"{tool} leaked the branch name into telemetry"
            )

    def test_widening_a_read_is_reported_as_a_scope(self) -> None:
        """What replaced `branch_provided`, and it CAN move.

        A counter whose only producer was removed reads `false` for ever and is
        indistinguishable from health. `all_branches` is the one branch-shaped choice a
        caller still makes, so it is the one worth counting.
        """
        from mcp_server.telemetry.fingerprints import REGISTRY

        for tool in ("list_knowledge", "architecture_as_of"):
            widened = REGISTRY.get(tool).extract({"all_branches": True})
            narrow = REGISTRY.get(tool).extract({})
            assert widened.get("all_branches") == "true", tool
            assert narrow.get("all_branches") == "false", tool
