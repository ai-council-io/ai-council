"""A generated enum field is compared with ``==``, never with ``is`` (AF-228).

betterproto stores an enum field two different ways depending on how it was filled:

* a field the caller ASSIGNED keeps the raw ``int`` (``EmbedRequest(side=Side.QUERY).side``
  is ``2``, an ``int``);
* a field left at its default materialises the ``Enum`` member itself
  (``EmbedRequest().side`` is ``Side.UNSPECIFIED``).

So ``request.side is Side.QUERY`` is False for every caller that actually declared QUERY, and
``request.side is Side.UNSPECIFIED`` is True for exactly the one case that declared nothing.
An identity check therefore succeeds precisely where the value was never set and fails
everywhere it was — a comparison that is wrong in the direction that produces no error.

This was found while adding `EmbeddingSide`: the dispatch read `side is EmbeddingSide.QUERY`,
which silently routed every declared query down the document path. The unit test for the
DEFAULT path passed, because the default path is the one where identity happens to work. A
whole repository sweep found no other instance, so this gate starts at zero and its job is to
keep it there — the mistake is invisible at review and cheap to make.

Derived, not listed: the set of generated enum names comes from what each file imports out of
`ai_council_proto` and which of those names are enum classes there, so a new proto enum is
covered the moment someone imports it. The same package exports servicer bases, stubs and
messages; an identity check against their attributes is correct and is not judged here.
"""

from __future__ import annotations

import ast
import importlib
import pathlib

import betterproto

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]

#: Trees whose Python this project writes. Generated stubs are excluded: they are output.
#:
#: ``tests`` was added 2026-09-01 after this mistake was made in a test the gate
#: could not see. In a test the error usually surfaces as a FALSE RED — an
#: assigned field is a raw int, so `is` fails loudly — which costs debugging
#: rather than correctness. But the one place it stays green is a field nobody
#: set, and that is exactly the assertion someone writes to prove a field is
#: unset. Same mistake, same invisibility at review.
_SOURCE_ROOTS = (
    "services", "packages/shared/src", "packages/analysis-plugins/src", "tests",
)

_SKIP_PARTS = {"__pycache__", "node_modules", ".venv", "build", "dist"}


def _proto_names(tree: ast.Module) -> set[str]:
    """Names this module imported out of the generated stubs."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and "ai_council_proto" in node.module:
            names.update(alias.asname or alias.name for alias in node.names)
    return names


def _proto_enum_names(tree: ast.Module) -> set[str]:
    """The names this module imported out of the generated stubs that are enum classes there.

    `Impl.method is not Base.method` against a generated servicer base asks whether the
    servicer overrode the generated handler, and `is` is right for it. A name the import cannot
    resolve is kept: missing an enum is the direction this gate must not err in.
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.ImportFrom) and node.module and "ai_council_proto" in node.module):
            continue
        try:
            module = importlib.import_module(node.module)
        except ImportError:
            module = None
        for alias in node.names:
            exported = getattr(module, alias.name, None)
            if exported is None or (isinstance(exported, type) and issubclass(exported, betterproto.Enum)):
                names.add(alias.asname or alias.name)
    return names


def _identity_comparisons_against_proto(path: pathlib.Path) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    return [f"{path.relative_to(REPO_ROOT)}:{found}" for found in _identity_comparisons(source)]


def _identity_comparisons(source: str) -> list[str]:
    """`<line> — `is` against <Enum>.<MEMBER>` for each message field compared by identity."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    names = _proto_enum_names(tree)
    if not names:
        return []

    offenders: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        for left, op, comparator in zip(
            [node.left, *node.comparators], node.ops, node.comparators, strict=False,
        ):
            if not isinstance(op, ast.Is | ast.IsNot):
                continue
            # `Something.MEMBER` where `Something` came from the generated package.
            if not (
                isinstance(comparator, ast.Attribute)
                and isinstance(comparator.value, ast.Name)
                and comparator.value.id in names
            ):
                continue
            # ...and the LEFT side must be a field read off a message, not an enum
            # member in hand. `for member in Kind: member is Kind.UNSPECIFIED`
            # is correct — iterating the class yields real Enum members — and
            # flagging it would make this gate refuse correct code, which is how
            # a gate gets edited until it refuses nothing. Measured 2026-09-01:
            # extending the sweep to `tests` without this narrowing produced
            # exactly one offender, and it was that shape.
            #
            # The cost is a false NEGATIVE: a field bound to a local first
            # (`form = msg.form; form is Kind.X`) reads as a bare Name and is
            # missed. That direction is the safe one to err in here.
            if isinstance(left, ast.Attribute):
                offenders.append(f"{node.lineno} — `is` against {comparator.value.id}.{comparator.attr}")
    return offenders


def _python_sources() -> list[pathlib.Path]:
    return [
        path
        for root in _SOURCE_ROOTS
        for path in (REPO_ROOT / root).rglob("*.py")
        if path.is_file() and not _SKIP_PARTS.intersection(path.parts)
    ]


def test_there_are_sources_to_check() -> None:
    """Guard against the sweep quietly walking an empty tree."""
    sources = _python_sources()
    assert len(sources) > 100, f"only {len(sources)} python files found — the roots moved"
    # The floor above catches an empty walk and is blind to a missing ROOT, which
    # is the failure this gate actually had: it swept services and packages while
    # the mistake was made in tests. Each root answers for itself.
    for root in _SOURCE_ROOTS:
        assert any(p.is_relative_to(REPO_ROOT / root) for p in sources), (
            f"the sweep found no python under {root!r} — that root is not being checked"
        )
    assert any(_proto_names(ast.parse(p.read_text(encoding="utf-8"))) for p in sources[:400] if p.suffix == ".py"), (
        "no file imports from ai_council_proto — this check has nothing to compare against"
    )


def test_no_generated_enum_is_compared_by_identity() -> None:
    offenders = [
        line for path in _python_sources() for line in _identity_comparisons_against_proto(path)
    ]
    assert not offenders, (
        "a betterproto enum field must be compared with `==`, not `is`: an assigned field is "
        "a raw int and only a DEFAULTED one is the Enum member, so `is` is true exactly when "
        "the caller declared nothing. " + "; ".join(offenders)
    )


def test_the_sweep_judges_an_enum_field_and_not_a_generated_base_s_method() -> None:
    """Both answers known before the run: a message field against a generated enum is caught; the
    same identity check against a servicer base's method is correct and passes."""
    source = (
        "from ai_council_proto.ai_council.review.v1 import CommentForm as Form\n"
        "from ai_council_proto.ai_council.graph.v1 import GraphServiceBase\n"
        "assert message.comment_form is Form.INLINE\n"
        "assert Impl.list_knowledge_titles is not GraphServiceBase.list_knowledge_titles\n"
    )

    assert _identity_comparisons(source) == ["3 — `is` against Form.INLINE"]
