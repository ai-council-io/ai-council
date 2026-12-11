"""Lint-style test enforcing that production code never instantiates
``grpclib.client.Channel`` directly.

All gRPC channels must be opened via the shared helpers
``create_channel`` / ``create_stub`` from
``packages/shared/src/ai_council_shared/grpc_client.py``. The shared
helpers are the single point where transport concerns (TLS, retries,
connection pooling, instrumentation) can be added without hunting
for direct ``Channel(...)`` constructions across the monorepo.

This test scans ``services/`` and ``packages/`` for direct
constructions and fails with the offending file paths. ``tests/`` are
out of scope — tests may construct channels directly for isolation.
"""
from __future__ import annotations

import ast
import importlib
import inspect
import pathlib
import pkgutil
import re
from collections.abc import Callable

import betterproto
import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]

SCANNED_ROOTS = ("services", "packages")

# Catch anything that looks like a value-position Channel(...) call:
#   channel = Channel(host=...)
#   self._channel = Channel(host, int(port))
#   return Channel(host, port)
# Type annotations (``-> Channel:``, ``Channel | None``) are not caught.
FORBIDDEN = re.compile(r"(?:=|return)\s*Channel\(")

# The shared helper itself is the only place allowed to instantiate
# Channel.  council-agent (T3.5) deliberately does NOT depend on
# ai-council-shared (shared drags in OpenTelemetry + Anthropic SDK +
# Jinja2 + pybreaker; agent ships to arbitrary developer VMs where
# every transitive dep costs install time and disk) and vendors a
# minimal equivalent at ``services/council-agent/src/council_agent/
# grpc_client.py``.  That file is the agent-scope "single point where
# transport changes land" — the spirit of the convention is
# preserved, the letter is the list below.
ALLOWED_FILES = frozenset(
    {
        REPO_ROOT / "packages" / "shared" / "src" / "ai_council_shared" / "grpc_client.py",
        REPO_ROOT / "services" / "council-agent" / "src" / "council_agent" / "grpc_client.py",
    }
)


def _iter_python_files() -> list[pathlib.Path]:
    files: list[pathlib.Path] = []
    for root in SCANNED_ROOTS:
        root_path = REPO_ROOT / root
        if not root_path.exists():
            continue
        for py in root_path.rglob("*.py"):
            parts = set(py.parts)
            if "__pycache__" in parts or ".venv" in parts or "tests" in parts:
                continue
            files.append(py)
    return files


def _scan(pattern: re.Pattern[str]) -> list[str]:
    violations: list[str] = []
    for py in _iter_python_files():
        if py in ALLOWED_FILES:
            continue
        text = py.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line):
                rel = py.relative_to(REPO_ROOT)
                violations.append(f"{rel}:{lineno}: {line.strip()}")
    return violations


def test_no_direct_channel_construction() -> None:
    violations = _scan(FORBIDDEN)
    assert not violations, (
        "Direct grpclib Channel(...) construction is forbidden in production "
        "code. Use ai_council_shared.grpc_client.create_channel / create_stub "
        "instead. Offending sites:\n  " + "\n  ".join(violations)
    )


# The closing half of the same convention. ``Channel.close()`` returns a
# coroutine in current grpclib and closes synchronously in older versions;
# calling it bare therefore leaves the socket open on the version we actually
# ship, and asyncio reports it much later as
# ``ERROR:asyncio:Unclosed connection: Channel('graph-service', 50052, ...)`` —
# far from the line that caused it. Eight production sites had this on
# 2026-07-28. ``close_channel_safely`` hides the version difference and swallows
# close-time errors (a poisoned channel must not block the next request).
#
# Matches ``<something>.close()`` only where the receiver's name says channel,
# so unrelated ``.close()`` calls (files, queues, breakers) are left alone.
# ``await channel.close()`` is caught too: it leaks nothing on the grpclib we
# pin, but breaks on a version whose ``close()`` returns None — the helper is
# the one form that is correct on both.
FORBIDDEN_CLOSE = re.compile(r"\b\w*channel\w*\.close\(\)", re.IGNORECASE)


def test_channels_are_closed_through_the_helper() -> None:
    violations = _scan(FORBIDDEN_CLOSE)
    assert not violations, (
        "A grpclib channel must be closed with `await close_channel_safely(...)` "
        "— a bare `.close()` is a coroutine that nobody awaits, so the socket "
        "stays open. Offending sites:\n  " + "\n  ".join(violations)
    )


# The same evasion, one level of indirection down. Twelve one-shot stub wrappers
# reached the channel's `close` through `getattr(channel, "close", None)` and
# hand-rolled the sync/async duck-type inline. The regex above matches
# `channel.close()` and sees none of it, so all twelve were outside the
# convention while looking like careful code — and each was a separate copy of a
# version difference the helper exists to hide.
FORBIDDEN_CLOSE_LOOKUP = re.compile(r"""getattr\(\s*\w*channel\w*\s*,\s*["']close["']""", re.IGNORECASE)


def test_a_channel_is_not_closed_through_a_lookup() -> None:
    violations = _scan(FORBIDDEN_CLOSE_LOOKUP)
    assert not violations, (
        "Reaching a channel's `close` through `getattr` re-implements, at each "
        "call site, the very version difference `close_channel_safely` exists to "
        "hide. Use the helper. Offending sites:\n  " + "\n  ".join(violations)
    )


# ---------------------------------------------------------------------------
# The stub half of the same convention.
#
# A channel opened through the helper and then handed to a BARE stub is the
# hole this file had for its whole life: the channel is correct, so the regexes
# above see nothing, while `SomeServiceStub(channel)` is built by betterproto
# with `timeout=None` — no deadline at all. `brief_me_on` could hang forever
# for exactly that reason, and 79 more sites had it (AF-152).
#
# The audit that found those 79 counted them BY CLASS NAME, and so missed the
# one that mattered most: `api_gateway/grpc_clients.py` built its stub from a
# variable (`stub_cls(channel)`), which no name-based search can see — and that
# proxy is the path every unary RPC of the REST surface takes. Hence two rules
# below rather than one: names, and then channels.
# ---------------------------------------------------------------------------

def _stub_classes() -> set[str]:
    """Every generated ``*ServiceStub``, read off the proto package.

    A roster, not a list: a service added next year inherits this rule without
    anyone remembering that this file exists. `Correctness must not depend on a
    hand-maintained registry`, applied to the gate that enforces it.
    """
    import ai_council_proto

    names: set[str] = set()
    for info in pkgutil.walk_packages(
        ai_council_proto.__path__, ai_council_proto.__name__ + ".",
    ):
        try:
            module = importlib.import_module(info.name)
        except Exception:  # noqa: BLE001 — an unimportable stub module is not this gate's subject
            continue
        for name, obj in vars(module).items():
            if (
                inspect.isclass(obj)
                and issubclass(obj, betterproto.ServiceStub)
                and obj is not betterproto.ServiceStub
            ):
                names.add(name)
    return names


def _sanctioned_channel_consumers() -> set[str]:
    """The functions a channel may legally be handed to.

    Derived from the helpers' own SIGNATURES — any public function in the
    shared helper (or council-agent's vendored equivalent) that declares a
    ``Channel`` parameter. So adding a new sanctioned way to use a channel is
    done by writing it in the helper, not by editing this test's allow-list.
    """
    import ai_council_shared.grpc_client as shared

    modules = [shared]
    try:
        import council_agent.grpc_client as vendored

        modules.append(vendored)
    except Exception:  # noqa: BLE001 — council-agent is not installed in every env
        pass

    consumers: set[str] = set()
    for module in modules:
        for name, obj in vars(module).items():
            if name.startswith("_") or not inspect.isfunction(obj):
                continue
            try:
                signature = inspect.signature(obj)
            except (TypeError, ValueError):  # pragma: no cover — builtins
                continue
            if any("Channel" in str(p.annotation) for p in signature.parameters.values()):
                consumers.add(name)
    return consumers


def _names_a_channel(identifier: str) -> bool:
    """True when the identifier's LAST word is "channel" — the noun the name ends with.

    `channel`, `graph_channel`, `_channel` and `get_channel` name one; `channel_factory` makes
    one, `channel_count` counts them, and `_zero_or_a_limit_a_channel_can_honour` is a pydantic
    validator about the hooks' delivery channels (ADR-149). Until 2026-09-24 the rule matched the
    word anywhere in the name, and that validator turned the whole-tree rule red.
    """
    words = [word for word in identifier.lower().split("_") if word]
    return bool(words) and words[-1] == "channel"


def _looks_like_a_channel(node: ast.expr) -> bool:
    """True for expressions whose text says "this is a channel".

    Deliberately textual: the alternative is type inference, and a gate that
    needs type inference to state its rule is a gate nobody can read. The
    shapes that occur are ``channel``, ``graph_channel``, ``self._channel`` and
    ``svc.get_channel()`` — each a name that ENDS in the noun
    (:func:`_names_a_channel`).

    What it cannot see, by construction: a channel held under a name that does
    not end in the word (``ch``, ``conn``, ``transport``) passes unseen — the
    same blind spot the earlier any-substring reading had.
    """
    if isinstance(node, ast.Name):
        return _names_a_channel(node.id)
    if isinstance(node, ast.Attribute):
        return _names_a_channel(node.attr)
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return _names_a_channel(name) and "create" not in name.lower()
    return False


def _names_bound_to_stub_classes(tree: ast.Module, roster: set[str]) -> set[str]:
    """Local names for roster classes in THIS file, aliases included.

    ``from ... import StateServiceStub as S`` then ``S(channel)`` is the same
    defect wearing a different name, and a scan that reads the roster's spelling
    instead of the file's would miss it.
    """
    bound: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in roster:
                    bound.add(alias.asname or alias.name)
    return bound


_AstCheck = Callable[[pathlib.Path, ast.Module], list[str]]


def _scan_ast(check: _AstCheck) -> list[str]:
    """Run ``check(path, tree)`` over every production file; collect findings."""
    violations: list[str] = []
    for py in _iter_python_files():
        if py in ALLOWED_FILES:
            continue
        try:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        except SyntaxError:  # pragma: no cover — a broken file fails elsewhere
            continue
        violations.extend(check(py, tree))
    return violations


def test_the_stub_roster_is_not_empty() -> None:
    """A scan against an empty roster is a green test that checks nothing."""
    roster = _stub_classes()
    assert len(roster) >= 10, (
        f"introspection found only {sorted(roster)} — every case below would pass "
        "vacuously"
    )


def test_the_sanctioned_consumer_list_is_not_empty() -> None:
    """Same, for the other half: an empty allow-list makes rule two absolute."""
    consumers = _sanctioned_channel_consumers()
    assert {"stub_for_channel", "close_channel_safely"} <= consumers, (
        f"the shared helper no longer exposes the channel-taking functions this "
        f"rule is written against; found {sorted(consumers)}"
    )


def _stub_construction_findings(roster: set[str]) -> _AstCheck:
    def check(py: pathlib.Path, tree: ast.Module) -> list[str]:
        bound = _names_bound_to_stub_classes(tree, roster)
        if not bound:
            return []
        out: list[str] = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in bound
            ):
                rel = py.relative_to(REPO_ROOT)
                out.append(f"{rel}:{node.lineno}: {node.func.id}(...)")
        return out

    return check


def test_no_direct_stub_construction() -> None:
    """Every stub is built by the helper, so every stub carries a deadline.

    AST rather than a regex, for two reasons a regex cannot cover: it must NOT
    fire on ``create_stub(StateServiceStub, host)`` (the name is an argument
    there, not a callee), and it must still fire when the constructor is split
    across lines.
    """
    violations = _scan_ast(_stub_construction_findings(_stub_classes()))
    assert not violations, (
        "A betterproto stub built directly gets `timeout=None` — no deadline at "
        "all — so a half-open HTTP/2 connection hangs the caller forever instead "
        "of failing. Use `create_stub(...)` (opens the channel too) or "
        "`stub_for_channel(...)` (when the channel already exists), and decide "
        "the deadline: generic default / `deadline_for_budget(budget)` / an "
        "explicit `timeout=None` for a stream. Offending sites:\n  "
        + "\n  ".join(violations)
    )


def _channel_handoff_findings(consumers: set[str]) -> _AstCheck:
    def check(py: pathlib.Path, tree: ast.Module) -> list[str]:
        out: list[str] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id in consumers or node.func.id == "create_stub":
                continue
            positional = [a for a in node.args if not isinstance(a, ast.Starred)]
            if len(positional) == 1 and _looks_like_a_channel(positional[0]):
                rel = py.relative_to(REPO_ROOT)
                out.append(f"{rel}:{node.lineno}: {node.func.id}(<channel>)")
        return out

    return check


def test_a_channel_is_handed_only_to_the_shared_helpers() -> None:
    """The rule the name-based one cannot state.

    `api_gateway/grpc_clients.py` built its stub as ``stub_cls(channel)`` — the
    class in a variable. No search for `StateServiceStub(` can see that, and it
    was the single most expensive instance of the defect, because that proxy is
    how every unary RPC of the REST surface is made. What identifies it is not
    the callee but the ARGUMENT: a channel went into a call that is not one of
    the sanctioned helpers.
    """
    violations = _scan_ast(_channel_handoff_findings(_sanctioned_channel_consumers()))
    assert not violations, (
        "A gRPC channel was handed to something other than the shared helpers. "
        "If that call builds a stub, it builds it without a deadline — use "
        "`stub_for_channel(stub_class, channel, timeout=...)`. If it is a new "
        "legitimate way to consume a channel, add it to the helper module (this "
        "rule reads the helper's signatures, not a list kept here). Offending "
        "sites:\n  " + "\n  ".join(violations)
    )


@pytest.mark.parametrize(
    ("source", "finder"),
    [
        (
            "from ai_council_proto.ai_council.state.v1 import StateServiceStub\n"
            "stub = StateServiceStub(channel)\n",
            "stub",
        ),
        (
            "from ai_council_proto.ai_council.state.v1 import StateServiceStub as S\n"
            "stub = S(channel)\n",
            "stub",
        ),
        ("stub = stub_cls(svc.get_channel())\n", "channel"),
        ("stub = stub_cls(channel)\n", "channel"),
        ("stub = stub_cls(graph_channel)\n", "channel"),
        ("stub = stub_cls(self._channel)\n", "channel"),
    ],
    ids=[
        "direct", "aliased", "variable-class-via-getter", "variable-class",
        "variable-class-prefixed-name", "variable-class-attribute",
    ],
)
def test_the_scanner_catches_what_it_claims_to(source: str, finder: str) -> None:
    """Proof the rules are not decorative — each shape is fed in and must be seen.

    Without this the whole file could be green because the AST walk never
    matched anything, which is indistinguishable from a clean tree. The aliased
    case is here because the import-alias handling is the part most likely to be
    dropped by a future simplification.
    """
    tree = ast.parse(source)

    synthetic = pathlib.Path(REPO_ROOT) / "synthetic.py"

    check = (
        _stub_construction_findings(_stub_classes())
        if finder == "stub"
        else _channel_handoff_findings(_sanctioned_channel_consumers())
    )
    assert check(synthetic, tree), f"the scanner did not see:\n{source}"


@pytest.mark.parametrize(
    "source",
    [
        # The validator that made the whole-tree rule red on 2026-09-24: "channel" there is a
        # hook DELIVERY channel (ADR-149), and the name only mentions the word.
        "limit = AfterValidator(_zero_or_a_limit_a_channel_can_honour)\n",
        "indexer = KnowledgeIndexer(channel_factory)\n",
        "report(channel_count)\n",
    ],
    ids=["a-validator-naming-delivery-channels", "a-factory", "a-count"],
)
def test_a_name_that_only_mentions_a_channel_is_not_one(source: str) -> None:
    """The counter-case to the shapes above. The rule reads names, so it must read them as
    nouns: `graph_channel` IS a channel, `channel_factory` MAKES one, and a validator named for
    the delivery channels of the hooks has nothing to do with gRPC. A false red here is not
    harmless — it teaches whoever trips it to rename code until the gate stops looking."""
    tree = ast.parse(source)
    synthetic = pathlib.Path(REPO_ROOT) / "synthetic.py"

    assert not _channel_handoff_findings(_sanctioned_channel_consumers())(synthetic, tree), (
        f"the scanner took a name that merely mentions a channel for a channel:\n{source}"
    )
