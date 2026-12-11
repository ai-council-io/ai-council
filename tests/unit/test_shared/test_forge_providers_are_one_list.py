"""Every place that must know the forges agrees with the one list (ADR-213).

`ai_council_shared.forge_providers.FORGE_PROVIDERS` is the list. Python readers import it;
this gate holds three things about them:

* the readers that CANNOT import it are read off their own artifacts and compared — the
  CHECK constraints the state-service models declare, forge-service's open provider table
  (the paid build's tests hold the full one), and the UI mirror;
* the readers that can import it do, rather than keeping a copy;
* nothing in the source spells the list again: a tuple, set, list or ``Literal`` naming two
  or more forges in Python, or two forge names on one line of the UI, fails here. That is
  the shape the twenty copies this list replaced had, and the shape the next one would have.

What this does NOT check: that a forge WORKS — each adapter has its own tests — or that a
running database carries the migrated constraint; the release gate applies migrations.
Nor does it see an equality test against one forge's name (``provider == "gitlab"``):
those are legitimate inside an adapter, and the defect they can carry — "not GitLab,
therefore GitHub" — is closed by the provider table, not by a grep.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from ai_council_shared.forge_providers import (
    FORGE_PROVIDER_KEYS,
    FORGE_PROVIDERS,
    LOCAL_PROVIDER,
    PROJECT_PROVIDER_KEYS,
    AuthMethod,
    ConnectStyle,
    auth_method_check_sql,
    provider_check_sql,
)
from ai_council_shared.merge_request_lines import (
    head_ref_of,
    line_of_head_ref,
    merge_request_number,
)

_ROOT = Path(__file__).resolve().parents[3]
_UI_SRC = _ROOT / "ui" / "src"
_UI_MIRROR = _UI_SRC / "lib" / "forge-providers.ts"
_THIS_LIST = _ROOT / "packages" / "shared" / "src" / "ai_council_shared" / "forge_providers.py"

#: Where Python source the gate scans lives. Migrations are frozen history — each carries
#: the literal it wrote — and generated stubs are not written by anyone.
_PY_ROOTS = (_ROOT / "services", _ROOT / "packages")
_PY_SKIP_PARTS = frozenset({"migrations", "proto-gen", "tests", "__pycache__", "node_modules"})


# --- the readers that cannot import the list -------------------------------------------


def test_the_model_constraints_are_derived_from_the_list() -> None:
    """A table's CHECK is the list, plus the non-forge values that table also holds.

    ``forge_installation`` is left out on purpose: it holds GitHub App installations only,
    its CHECK predates this list and still admits ``gitlab``, and no forge connected any
    other way ever writes a row there — narrowing it would be a migration with nothing to gain.
    """
    from sqlalchemy import CheckConstraint, Table
    from state_service.models import ForgeCredential, OAuthState, Repository, UserOAuthToken

    expected = {
        (Repository, "ck_repositories_provider"): provider_check_sql(extra=(LOCAL_PROVIDER,)),
        (ForgeCredential, "ck_forge_credential_provider"): provider_check_sql(),
        (UserOAuthToken, "ck_user_oauth_token_provider"): provider_check_sql(
            extra=("google_drive",),
        ),
        (OAuthState, "ck_oauth_state_provider"): provider_check_sql(extra=("google_drive",)),
    }
    for (model, name), clause in expected.items():
        table = model.__table__
        assert isinstance(table, Table)
        checks = [
            str(constraint.sqltext) for constraint in table.constraints
            if isinstance(constraint, CheckConstraint) and constraint.name == name
        ]
        assert checks == [clause], (model.__name__, name, checks)


_MIGRATIONS = _ROOT / "services" / "state-service" / "src" / "state_service" / "migrations" / "versions"
#: The first migration that states its provider sets as ``PROVIDER_CHECKS``. Every one before it
#: wrote the original pair of forges and nothing else — frozen history, not a list to maintain.
_FIRST_DECLARING_MIGRATION = 79
_ORIGINAL_FORGES = frozenset({"gitlab", "github"})
#: What the provider tables hold besides forges: a directory on disk, a document source.
_NOT_FORGES = frozenset({LOCAL_PROVIDER, "google_drive"})


def _newest_migration_naming(text: str) -> Path:
    naming = sorted(
        path for path in _MIGRATIONS.glob("[0-9][0-9][0-9]_*.py") if text in path.read_text()
    )
    assert naming, f"no migration names {text}"
    return naming[-1]


def _values(clause: str) -> set[str]:
    inside = clause[clause.index("(") + 1 : clause.rindex(")")]
    return {value.strip().strip("'") for value in inside.split(",")}


def _database_forges(constraint: str) -> set[str]:
    """The forges a freshly migrated database admits under ``constraint``.

    Read from the NEWEST migration naming it — what ``alembic upgrade head`` leaves in force.
    From :data:`_FIRST_DECLARING_MIGRATION` on, a migration that rewrites a provider CHECK
    states it as ``PROVIDER_CHECKS = {"<constraint>": "provider IN (...)"}``; a file that names
    the constraint without one fails loudly rather than being read as the old pair.
    """
    newest = _newest_migration_naming(constraint)
    number = int(newest.name[:3])
    if number < _FIRST_DECLARING_MIGRATION:
        return set(_ORIGINAL_FORGES)
    tree = ast.parse(newest.read_text())
    declared = {
        target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
        for target in node.targets if isinstance(target, ast.Name)
    }
    assert "PROVIDER_CHECKS" in declared, f"{newest.name} names {constraint} with no PROVIDER_CHECKS"
    checks = ast.literal_eval(declared["PROVIDER_CHECKS"])
    return _values(checks[constraint]) - _NOT_FORGES


@pytest.mark.parametrize("constraint", [
    "ck_repositories_provider", "ck_forge_credential_provider",
    "ck_user_oauth_token_provider", "ck_oauth_state_provider",
])
def test_the_database_admits_exactly_the_listed_forges(constraint: str) -> None:
    assert _database_forges(constraint) == set(FORGE_PROVIDER_KEYS), (
        f"{constraint}: a forge in the list needs a migration that admits it"
    )


def test_the_database_admits_exactly_the_credential_methods() -> None:
    """``forge_credential.auth_method``: the newest migration's CHECK, the model's, the list."""
    from sqlalchemy import CheckConstraint, Table
    from state_service.models import ForgeCredential

    newest = _newest_migration_naming("ck_forge_credential_auth_method")
    found = re.findall(r'_AUTH_METHOD_CHECK = "([^"]+)"', newest.read_text())
    assert len(found) == 1, f"{newest.name} carries {len(found)} _AUTH_METHOD_CHECK assignments"
    assert found[0] == auth_method_check_sql()
    table = ForgeCredential.__table__
    assert isinstance(table, Table)
    model = [
        str(c.sqltext) for c in table.constraints
        if isinstance(c, CheckConstraint) and c.name == "ck_forge_credential_auth_method"
    ]
    assert model == [auth_method_check_sql()]


def test_the_open_forge_table_routes_listed_forges_down_their_own_road() -> None:
    """The open build may route fewer forges than the list names — the rest come from the
    extension (ADR-230), and the paid build's tests hold it to every one. What the open
    table routes, it routes as the list says the forge is connected."""
    from forge_service.provider_table import INSTALLATION, OPEN_TABLE, OPEN_USER_SCOPED

    by_style = {
        style: {key for key, spec in FORGE_PROVIDERS.items() if spec.connect_style is style}
        for style in ConnectStyle
    }
    assert set(OPEN_USER_SCOPED) <= by_style[ConnectStyle.OAUTH_CODE], set(OPEN_USER_SCOPED)
    assert set(INSTALLATION) == by_style[ConnectStyle.APP_INSTALLATION]
    assert OPEN_TABLE.provider_keys <= FORGE_PROVIDER_KEYS
    for key, forge in OPEN_USER_SCOPED.items():
        assert forge.provider == key, (key, forge)


def test_an_open_forge_the_list_connects_with_a_token_can_check_one() -> None:
    """Both directions, for the forges the open build routes: a forge the list lets people
    paste a token for has a check of it in EVERY edition forge-service speaks it in, and a
    check exists only where the list offers the road (ADR-213). One edition without a check
    would refuse the token at one instance of a forge the card offers it for. The same holds
    for the paid build, in its own tests."""
    from forge_service.provider_table import OPEN_USER_SCOPED

    offered = {
        k for k, spec in FORGE_PROVIDERS.items()
        if AuthMethod.PERSONAL_TOKEN in spec.auth_methods and k in OPEN_USER_SCOPED
    }
    checked_everywhere = {
        k for k, forge in OPEN_USER_SCOPED.items()
        if all(edition.verify_token is not None for edition in forge.editions)
    }
    checked_anywhere = {
        k for k, forge in OPEN_USER_SCOPED.items()
        if any(edition.verify_token is not None for edition in forge.editions)
    }
    assert offered == checked_everywhere == checked_anywhere


def _ui_mirror_entries() -> dict[str, str]:
    """Each provider's object literal in the mirror, keyed by its ``key``."""
    source = _UI_MIRROR.read_text()
    entries = {
        match.group(1): match.group(0)
        for match in re.finditer(r"\{\s*key:\s*'([^']+)'.*?\n  \}", source, re.S)
    }
    assert entries, f"{_UI_MIRROR} names no provider — the parse found nothing to compare"
    return entries


def test_the_ui_mirror_lists_the_same_forges() -> None:
    entries = _ui_mirror_entries()
    assert set(entries) == set(FORGE_PROVIDER_KEYS)
    for key, spec in FORGE_PROVIDERS.items():
        entry = entries[key]
        for ts_field, value in (
            ("displayName", spec.display_name),
            ("connectStyle", str(spec.connect_style)),
            ("defaultInstanceUrl", spec.default_instance_url),
            ("changeNoun", spec.change_noun),
            ("changeSigil", spec.change_sigil),
            ("forkLinePrefix", spec.fork_line_prefix),
        ):
            assert f"{ts_field}: '{value}'" in entry, (key, ts_field, value)
        assert f"needsInstanceUrl: {'true' if spec.needs_instance_url else 'false'}" in entry, key
        methods = set(re.findall(r"'([a-z_]+)'", entry.split("authMethods:", 1)[1].split("]")[0]))
        assert methods == {str(method) for method in spec.auth_methods}, (key, methods)


# --- the readers that can import it do -------------------------------------------------


def test_the_services_that_import_the_list_do_not_restate_it() -> None:
    from api_gateway.routes import forge_admin, forge_credentials, forge_oauth
    from orchestrator_service.activities import project_poll, seed_knowledge_from_history
    from state_service import connection_rpcs, project_wire

    assert connection_rpcs._FORGE_CREDENTIAL_PROVIDERS is FORGE_PROVIDER_KEYS
    assert project_wire._PROJECT_PROVIDERS is PROJECT_PROVIDER_KEYS
    for route in (forge_admin, forge_credentials, forge_oauth):
        assert route._KNOWN_PROVIDERS is FORGE_PROVIDER_KEYS, route.__name__
    assert project_poll._FORGE_PROVIDERS is FORGE_PROVIDER_KEYS
    assert seed_knowledge_from_history.FORGE_PROVIDERS is FORGE_PROVIDER_KEYS


def test_a_merge_request_line_is_named_by_its_forge() -> None:
    """Every forge that keeps heads in the target round-trips; every prefix numbers a line."""
    for key, spec in FORGE_PROVIDERS.items():
        line = f"{spec.fork_line_prefix}/53258"
        assert merge_request_number(line) == 53258, key
        if spec.head_ref_format:
            ref = head_ref_of(key, 53258)
            assert ref == spec.head_ref_format.format(number=53258)
            assert line_of_head_ref(ref) == line
        else:
            assert head_ref_of(key, 53258) == "", key
    prefixes = [spec.fork_line_prefix for spec in FORGE_PROVIDERS.values()]
    assert len(prefixes) == len(set(prefixes)), "two forges would name one line"
    # Control: an ordinary branch is not a merge-request line.
    assert merge_request_number("feature/x") == 0


def test_the_mirror_recognises_every_forge_s_missing_head() -> None:
    from orchestrator_service.activities.clone_repo import _MISSING_MERGE_REQUEST_REF_RE

    for key, spec in FORGE_PROVIDERS.items():
        # A forge that keeps no head ref in the target has its heads fetched from the fork, by
        # its branch there (ADR-213): a branch gone from the fork is named the same way.
        ref = spec.head_ref_format.format(number=9) if spec.head_ref_format else "refs/heads/feature"
        stderr = f"fatal: couldn't find remote ref {ref}\n"
        assert _MISSING_MERGE_REQUEST_REF_RE.findall(stderr) == [ref], key
    assert _MISSING_MERGE_REQUEST_REF_RE.findall("fatal: couldn't find remote ref main") == []


# --- nothing spells it again -----------------------------------------------------------


def _forge_names_in(node: ast.AST) -> list[str]:
    elements: list[ast.expr] = []
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        elements = list(node.elts)
    elif isinstance(node, ast.Subscript) and _is_literal(node.value):
        inner = node.slice
        elements = list(inner.elts) if isinstance(inner, ast.Tuple) else [inner]
    return [
        element.value for element in elements
        if isinstance(element, ast.Constant) and element.value in FORGE_PROVIDER_KEYS
    ]


def _is_literal(node: ast.expr) -> bool:
    return (isinstance(node, ast.Name) and node.id == "Literal") or (
        isinstance(node, ast.Attribute) and node.attr == "Literal"
    )


def _hand_lists_in_python(source: str) -> list[int]:
    """Lines holding a list of two or more forges — each line once (a ``Literal[...]`` is
    both a subscript and the tuple inside it)."""
    return sorted({
        node.lineno for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.expr)
        and len(set(_forge_names_in(node))) >= 2  # noqa: PLR2004 — a list names several
    })


def _python_sources() -> list[Path]:
    found: list[Path] = []
    for root in _PY_ROOTS:
        for path in root.rglob("*.py"):
            if _PY_SKIP_PARTS.intersection(path.parts) or path == _THIS_LIST:
                continue
            found.append(path)
    return found


_TS_FORGE_LITERAL = re.compile(r"'(" + "|".join(sorted(FORGE_PROVIDER_KEYS)) + r")'")


def _hand_lists_in_ts(source: str) -> list[int]:
    return [
        number for number, line in enumerate(source.splitlines(), start=1)
        if len(set(_TS_FORGE_LITERAL.findall(line))) >= 2  # noqa: PLR2004
    ]


def _ts_sources() -> list[Path]:
    return [
        path for path in _UI_SRC.rglob("*.ts*")
        if path != _UI_MIRROR and ".test." not in path.name
    ]


def test_the_instruments_can_see_a_hand_written_list() -> None:
    """Positive controls: each shape the scan exists for is found; a single name is not."""
    assert _hand_lists_in_python('X = ("gitlab", "github")') == [1]
    assert _hand_lists_in_python('X = frozenset({"github", "gitlab"})') == [1]
    assert _hand_lists_in_python('if p in ["gitlab", "github"]: pass') == [1]
    assert _hand_lists_in_python('P = Literal["gitlab", "github", "local"]') == [1]
    assert _hand_lists_in_python('if p == "gitlab": pass') == []
    assert _hand_lists_in_ts("type P = 'gitlab' | 'github'") == [1]
    assert _hand_lists_in_ts("return only === 'github' || only === 'gitlab'") == [1]
    assert _hand_lists_in_ts("if (p === 'github') return x") == []


@pytest.mark.parametrize("kind", ["python", "ui"])
def test_no_source_spells_the_list_by_hand(kind: str) -> None:
    sources = _python_sources() if kind == "python" else _ts_sources()
    assert sources, f"the {kind} scan found no files — the instrument is broken, not the code"
    scan = _hand_lists_in_python if kind == "python" else _hand_lists_in_ts
    offenders = [
        f"{path.relative_to(_ROOT)}:{line}"
        for path in sources
        for line in scan(path.read_text())
    ]
    assert not offenders, (
        "these spell the forges by hand — read ai_council_shared.forge_providers "
        f"(or ui/src/lib/forge-providers.ts) instead: {offenders}"
    )


def test_every_forge_can_send_a_person_back() -> None:
    """A forge's OAuth redirect carries no token: the auth middleware lets the callback of
    every forge in the list through, and its set is built from the list, not beside it."""
    from api_gateway.middleware.auth import PUBLIC_PATHS

    callbacks = {path for path in PUBLIC_PATHS if path.startswith("/api/v1/auth/forge/")}
    assert callbacks == {f"/api/v1/auth/forge/{key}/callback" for key in FORGE_PROVIDERS}
