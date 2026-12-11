"""The call-edge core: an edge only where exactly one project method answers the call.

Measured on Keycloak, 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 1):
CALLS held 10 edges for 73 818 Java methods; only the Python plugin built call edges. The core is
language-agnostic — a plugin reports its classes and its call sites, the core applies the lookup
order and refuses every call two candidates could answer. These tests drive it with a hand-built
index; the per-language tests drive it through the real plugins.
"""

from __future__ import annotations

from ai_council_plugins.l3_metrics._calls import (
    ANY_NAME,
    EXTERNAL,
    MACRO,
    CallIndex,
    CallSite,
    ClassInfo,
    MemberOf,
    MethodInfo,
    Receiver,
    ScopeEntry,
    resolve_calls,
)
from ai_council_plugins.l3_metrics._identity import overload_suffix
from ai_council_shared.edge_provenance import resolve_provenance

_ROOT = frozenset({"toString", "equals", "hashCode"})


def _method(owner: str, name: str, *arities: int, variadic_min: int | None = None) -> MethodInfo:
    return MethodInfo(fqn=f"{owner}.{name}", arities=frozenset(arities), variadic_min=variadic_min)


def _cls(
    fqn: str,
    *methods: MethodInfo,
    superclasses: tuple[str, ...] = (),
    interfaces: tuple[str, ...] = (),
    unknown_base: bool = False,
    enclosing: str | None = None,
    conflicts: frozenset[str] = frozenset(),
    open_members: bool = False,
    unknown_superclass: bool = False,
) -> ClassInfo:
    by_name: dict[str, list[MethodInfo]] = {}
    for m in methods:
        # An overload's fqn carries `@<hash>` after its name (ADR on node identity, 2026-10-01).
        by_name.setdefault(m.fqn.rsplit(".", 1)[-1].split("@")[0], []).append(m)
    return ClassInfo(
        fqn=fqn,
        methods={name: tuple(overloads) for name, overloads in by_name.items()},
        superclasses=superclasses,
        interfaces=interfaces,
        has_unknown_base=unknown_base,
        enclosing=enclosing,
        conflicts=conflicts,
        open_members=open_members,
        unknown_superclass=unknown_superclass,
    )


def _index(*classes: ClassInfo, scopes: dict[str, dict[str, list[ScopeEntry]]] | None = None) -> CallIndex:
    return CallIndex(classes={c.fqn: c for c in classes}, scopes=scopes or {}, root_members=_ROOT)


def _call(name: str, arity: int = 0, *, receiver: Receiver = Receiver.IMPLICIT, caller_class: str | None = "C",
          target_class: str | None = None, scope: str | None = None, external: bool = False) -> CallSite:
    return CallSite(caller="C.caller", name=name, arity=arity, line=7, receiver=receiver,
                    caller_class=caller_class, target_class=target_class, scope=scope, external=external)


def _one(index: CallIndex, site: CallSite) -> str | None:
    edges = resolve_calls([site], index).edges
    assert len(edges) <= 1
    return edges[0].target_fqn if edges else None


class TestTheCallersOwnHierarchy:
    def test_an_implicit_call_reaches_the_method_of_the_callers_class(self) -> None:
        index = _index(_cls("C", _method("C", "build", 0), _method("C", "post", 0)))

        assert _one(index, _call("post")) == "C.post"

    def test_an_inherited_method_is_found_up_the_superclass_chain(self) -> None:
        index = _index(
            _cls("C", _method("C", "build", 0), superclasses=("B",)),
            _cls("B", superclasses=("A",)),
            _cls("A", _method("A", "post", 1)),
        )

        assert _one(index, _call("post", 1)) == "A.post"

    def test_the_most_derived_declaration_wins(self) -> None:
        index = _index(
            _cls("C", _method("C", "post", 0), superclasses=("B",)),
            _cls("B", _method("B", "post", 0)),
        )

        assert _one(index, _call("post")) == "C.post"

    def test_an_overload_of_another_arity_up_the_chain_is_the_one_called(self) -> None:
        """Java overload resolution spans the hierarchy: C.post(1) does not answer post(a, b)."""
        index = _index(
            _cls("C", _method("C", "post", 1), superclasses=("B",)),
            _cls("B", _method("B", "post", 2)),
        )

        assert _one(index, _call("post", 2)) == "B.post"

    def test_varargs_accept_any_count_above_the_fixed_ones(self) -> None:
        index = _index(_cls("C", _method("C", "log", variadic_min=1)))

        assert [e.target_fqn for e in resolve_calls([_call("log", 3)], index).edges] == ["C.log"]
        assert resolve_calls([_call("log", 0)], index).edges == [], (
            "below the fixed parameters no declaration accepts the call"
        )

    def test_this_receiver_reads_only_the_callers_hierarchy(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0), enclosing="Outer"),
            _cls("Outer", _method("Outer", "post", 0)),
        )

        assert _one(index, _call("post", receiver=Receiver.SELF)) is None, "this.post() is not the outer post()"
        assert _one(index, _call("post")) == "Outer.post", "control: the implicit call reaches the enclosing class"


class TestNothingIsGuessed:
    def test_two_interfaces_declaring_the_name_are_ambiguous(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0), interfaces=("I1", "I2")),
            _cls("I1", _method("I1", "post", 0)),
            _cls("I2", _method("I2", "post", 0)),
        )

        assert _one(index, _call("post")) is None

    def test_a_single_interface_declaration_answers(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0), interfaces=("I1",)),
            _cls("I1", _method("I1", "post", 0)),
        )

        assert _one(index, _call("post")) == "I1.post"

    def test_the_superclass_chain_answers_before_interfaces(self) -> None:
        index = _index(
            _cls("C", superclasses=("B",), interfaces=("I1",)),
            _cls("B", _method("B", "post", 0)),
            _cls("I1", _method("I1", "post", 0)),
        )

        assert _one(index, _call("post")) == "B.post"

    def test_two_superclasses_declaring_the_name_are_ambiguous(self) -> None:
        """C++ multiple inheritance: the same name in two bases does not compile, and is not guessed."""
        index = _index(
            _cls("C", superclasses=("B1", "B2")),
            _cls("B1", _method("B1", "post", 0)),
            _cls("B2", _method("B2", "post", 0)),
        )

        assert _one(index, _call("post")) is None

    def test_an_unknown_base_may_declare_the_name(self) -> None:
        """`class C extends LibraryType`: the library type's members are unknown, so an implicit call
        not answered by project code may be one of them — and an enclosing class must not claim it."""
        index = _index(
            _cls("C", _method("C", "x", 0), unknown_base=True, enclosing="Outer"),
            _cls("Outer", _method("Outer", "post", 0)),
        )

        assert _one(index, _call("post")) is None

    def test_a_library_superclass_comes_before_the_project_interfaces(self) -> None:
        """`class C extends LibraryBase implements I`: if the library class declares `m`, the compiler
        names it, not `I.m` — and the project cannot tell whether it does."""
        index = _index(
            _cls("C", _method("C", "x", 0), interfaces=("I",), unknown_base=True, unknown_superclass=True),
            _cls("I", _method("I", "m", 0)),
        )

        result = resolve_calls([_call("m", receiver=Receiver.SELF)], index)

        assert result.edges == []
        assert result.unresolved == {"library": 1}

    def test_control_a_library_interface_leaves_the_project_interface_answering(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0), interfaces=("I",), unknown_base=True),
            _cls("I", _method("I", "m", 0)),
        )

        assert _one(index, _call("m", receiver=Receiver.SELF)) == "I.m"

    def test_a_project_declaration_still_answers_below_an_unknown_base(self) -> None:
        index = _index(_cls("C", _method("C", "post", 0), unknown_base=True))

        assert _one(index, _call("post")) == "C.post"

    def test_a_root_member_never_falls_through_to_the_enclosing_class(self) -> None:
        """Every class inherits toString from the root type, so the inner class answers it itself."""
        index = _index(
            _cls("C", _method("C", "x", 0), enclosing="Outer"),
            _cls("Outer", _method("Outer", "toString", 0)),
        )

        assert _one(index, _call("toString")) is None

    def test_no_declaration_of_the_arity_means_no_edge(self) -> None:
        index = _index(_cls("C", _method("C", "post", 1)))

        assert _one(index, _call("post", 3)) is None

    def test_an_unresolved_call_is_counted_by_reason(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0), interfaces=("I1", "I2")),
            _cls("I1", _method("I1", "post", 0)),
            _cls("I2", _method("I2", "post", 0)),
        )
        sites = [
            _call("post"),
            _call("missing"),
            _call("go", receiver=Receiver.TYPED, target_class=None),
        ]

        result = resolve_calls(sites, index)

        assert result.edges == []
        assert result.unresolved == {"ambiguous": 1, "no_declaration": 1, "unknown_receiver": 1}
        assert result.per_caller == {"C.caller": (3, 0)}


class TestReceiversNamingAType:
    def test_a_static_call_reads_the_named_class(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Util", _method("Util", "parse", 1)),
        )

        assert _one(index, _call("parse", 1, receiver=Receiver.TYPE, target_class="Util")) == "Util.parse"

    def test_a_typed_receiver_reads_its_declared_class_and_its_supertypes(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Session", superclasses=("Base",)),
            _cls("Base", _method("Base", "close", 0)),
        )

        assert _one(index, _call("close", receiver=Receiver.TYPED, target_class="Session")) == "Base.close"

    def test_super_skips_the_callers_own_declaration(self) -> None:
        index = _index(
            _cls("C", _method("C", "post", 0), superclasses=("B",)),
            _cls("B", _method("B", "post", 0)),
        )

        assert _one(index, _call("post", receiver=Receiver.SUPER)) == "B.post"

    def test_super_with_an_unknown_superclass_is_not_guessed(self) -> None:
        index = _index(_cls("C", _method("C", "post", 0), unknown_base=True))

        assert _one(index, _call("post", receiver=Receiver.SUPER)) is None


class TestFreeFunctions:
    def test_an_implicit_call_with_no_class_member_reaches_the_scope_function(self) -> None:
        index = _index(scopes={"file.kt": {"helper": [_method("pkg", "helper", 2)]}})

        site = _call("helper", 2, caller_class=None, scope="file.kt")

        assert _one(index, site) == "pkg.helper"

    def test_two_scope_functions_of_one_arity_are_ambiguous(self) -> None:
        index = _index(scopes={"a.c": {"init": [_method("a", "init", 0), _method("b", "init", 0)]}})

        assert _one(index, _call("init", caller_class=None, scope="a.c")) is None

    def test_a_class_member_shadows_a_scope_function(self) -> None:
        index = _index(
            _cls("C", _method("C", "helper", 0)),
            scopes={"f": {"helper": [_method("pkg", "helper", 0)]}},
        )

        assert _one(index, _call("helper", scope="f")) == "C.helper"


class TestMembersAClassTakesInWhole:
    """PHP traits: their methods become the class's own, ahead of anything it inherits."""

    def test_two_members_answering_one_name_at_a_classs_own_level_are_ambiguous(self) -> None:
        index = _index(
            _cls("C", _method("T1", "hello", 0), superclasses=("P",), conflicts=frozenset({"hello"})),
            _cls("P", _method("P", "hello", 0)),
        )

        result = resolve_calls([_call("hello", receiver=Receiver.SELF)], index)

        assert result.edges == []
        assert result.unresolved == {"ambiguous": 1}

    def test_members_the_project_does_not_have_stop_the_lookup_before_the_superclass(self) -> None:
        index = _index(
            _cls("C", _method("C", "own", 0), superclasses=("P",), open_members=True),
            _cls("P", _method("P", "help", 0)),
        )

        assert _one(index, _call("own", receiver=Receiver.SELF)) == "C.own"
        result = resolve_calls([_call("help", receiver=Receiver.SELF)], index)
        assert result.edges == []
        assert result.unresolved == {"library": 1}

    def test_control_without_them_the_superclass_answers(self) -> None:
        index = _index(_cls("C", _method("C", "own", 0), superclasses=("P",)), _cls("P", _method("P", "help", 0)))

        assert _one(index, _call("help", receiver=Receiver.SELF)) == "P.help"


class TestAMacroIsExpandedNotCalled:
    """C and C++: the preprocessor replaces a macro's name before the compiler sees a call."""

    def test_a_name_only_a_macro_answers_is_counted_as_a_macro(self) -> None:
        index = _index(scopes={"a.c": {"twice": [MACRO], ANY_NAME: [EXTERNAL]}})

        result = resolve_calls([_call("twice", 1, caller_class=None, scope="a.c")], index)

        assert result.edges == []
        assert result.unresolved == {"macro": 1}

    def test_a_macro_beside_a_function_of_its_name_is_ambiguous(self) -> None:
        index = _index(scopes={"a.c": {"area": [_method("a", "area", 1), MACRO]}})

        result = resolve_calls([_call("area", 1, caller_class=None, scope="a.c")], index)

        assert result.edges == []
        assert result.unresolved == {"ambiguous": 1}


class TestForeignReceivers:
    def test_a_receiver_of_a_foreign_type_is_counted_as_library(self) -> None:
        """`String s; s.trim()` — the type is known and is not project code: no edge, and the count
        says the call left the project rather than that its receiver was unknown."""
        index = _index(_cls("C", _method("C", "trim", 0)))

        result = resolve_calls([_call("trim", receiver=Receiver.TYPED, external=True)], index)

        assert result.edges == []
        assert result.unresolved == {"library": 1}


class TestImportedMembers:
    """Java `import static C.m` / `import static C.*`: the name is looked up in C's hierarchy."""

    def test_a_member_imported_by_name_is_looked_up_in_its_class_hierarchy(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Util", superclasses=("BaseUtil",)),
            _cls("BaseUtil", _method("BaseUtil", "parse", 1)),
            scopes={"f": {"parse": [MemberOf("Util")]}},
        )

        assert _one(index, _call("parse", 1, scope="f")) == "BaseUtil.parse"

    def test_a_wholesale_import_of_foreign_code_makes_a_project_match_ambiguous(self) -> None:
        """`import static org.junit.Assert.*` beside a project class imported the same way: the
        foreign class may declare the name too, and overloads across both are legal."""
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Checks", _method("Checks", "assertNames", 2)),
            scopes={"f": {ANY_NAME: [MemberOf("Checks"), EXTERNAL]}},
        )

        result = resolve_calls([_call("assertNames", 2, scope="f")], index)

        assert result.edges == []
        assert result.unresolved == {"ambiguous": 1}

    def test_control_the_same_wholesale_import_alone_answers(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Checks", _method("Checks", "assertNames", 2)),
            scopes={"f": {ANY_NAME: [MemberOf("Checks")]}},
        )

        assert _one(index, _call("assertNames", 2, scope="f")) == "Checks.assertNames"

    def test_a_name_imported_one_by_one_shadows_the_wholesale_imports(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Checks", _method("Checks", "same", 0)),
            _cls("Other", _method("Other", "same", 0)),
            scopes={"f": {"same": [MemberOf("Checks")], ANY_NAME: [MemberOf("Other"), EXTERNAL]}},
        )

        assert _one(index, _call("same", scope="f")) == "Checks.same"

    def test_a_member_imported_by_name_from_foreign_code_is_library(self) -> None:
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Util", _method("Util", "helper", 0)),
            scopes={"f": {"helper": [EXTERNAL], ANY_NAME: [MemberOf("Util")]}},
        )

        result = resolve_calls([_call("helper", scope="f")], index)

        assert result.edges == []
        assert result.unresolved == {"library": 1}

    def test_a_name_nothing_imports_is_foreign_when_foreign_code_is_imported_wholesale(self) -> None:
        index = _index(_cls("C", _method("C", "x", 0)), scopes={"f": {ANY_NAME: [EXTERNAL]}})

        assert resolve_calls([_call("assertTrue", 1, scope="f")], index).unresolved == {"library": 1}

    def test_a_class_with_a_foreign_base_imported_wholesale_may_declare_any_name(self) -> None:
        """`class Assert extends org.junit.Assert`: importing it wholesale imports junit's members."""
        index = _index(
            _cls("C", _method("C", "x", 0)),
            _cls("Assert", _method("Assert", "assertNames", 2), unknown_base=True),
            scopes={"f": {ANY_NAME: [MemberOf("Assert")]}},
        )

        assert _one(index, _call("assertNames", 2, scope="f")) == "Assert.assertNames"
        assert resolve_calls([_call("assertEquals", 2, scope="f")], index).unresolved == {"library": 1}


def test_an_edge_names_how_it_was_resolved_where_and_how_sure() -> None:
    index = _index(_cls("C", _method("C", "post", 0), _method("C", "put", 0)))

    result = resolve_calls([_call("post"), _call("put", receiver=Receiver.SELF)], index)

    assert [(e.edge_type, e.source_fqn, e.target_fqn) for e in result.edges] == [
        ("CALLS", "C.caller", "C.post"), ("CALLS", "C.caller", "C.put"),
    ]
    assert [e.properties["resolution"] for e in result.edges] == ["implicit", "this"]
    assert all(e.properties["line"] == 7 for e in result.edges)
    assert all(e.properties["confidence"] == 1.0 for e in result.edges)
    assert all(resolve_provenance(e.edge_type, e.properties) == "EXTRACTED" for e in result.edges), (
        "one target by the language's own lookup is read from the source, not guessed — and the "
        "central rule the writer applies must say so, not a label the core stamps itself"
    )
    assert all("provenance" not in e.properties for e in result.edges)


def test_one_caller_calling_one_target_twice_is_one_edge_and_two_sites() -> None:
    index = _index(_cls("C", _method("C", "post", 0)))
    first = _call("post")
    again = CallSite(caller="C.caller", name="post", arity=0, line=9, receiver=Receiver.IMPLICIT, caller_class="C")

    result = resolve_calls([first, again], index)

    assert [(e.target_fqn, e.properties["line"]) for e in result.edges] == [("C.post", 7)]
    assert result.per_caller == {"C.caller": (2, 2)}


class TestOverloadsAreEntitiesOfTheirOwn:
    """Overloads of one name are separate methods, each a node of its own (node identity, 2026-10-01).

    Until then the plugins keyed a method by class and name, so every overload was one node and the
    core only had to decide WHICH CLASS answers. Keycloak lost ~4 000 methods that way (measured
    2026-10-01: 3 006 overload sets, 7 125 methods). Now the arity picks the overload when it can;
    when several overloads of the answering class take the call's arity, the call is drawn to each of
    them and marked — the owner's decision: a reader keeps "who calls this", and is told it is one of k.
    """

    def test_the_arity_names_the_overload(self) -> None:
        index = _index(_cls("C", _method("C", "post@a", 1), _method("C", "post@b", 2)))

        (edge,) = resolve_calls([_call("post", 2)], index).edges

        assert edge.target_fqn == "C.post@b"
        assert edge.properties["confidence"] == 1.0
        assert resolve_provenance("CALLS", edge.properties) == "EXTRACTED"

    def test_overloads_of_one_arity_are_each_drawn_and_marked(self) -> None:
        index = _index(_cls("C", _method("C", "make@s", 1), _method("C", "make@i", 1), _method("C", "make@n", 0)))

        result = resolve_calls([_call("make", 1)], index)

        assert sorted(e.target_fqn for e in result.edges) == ["C.make@i", "C.make@s"]
        for edge in result.edges:
            assert edge.properties["candidates"] == 2
            assert "confidence" not in edge.properties
            assert resolve_provenance("CALLS", edge.properties) == "INFERRED"
        assert result.metadata()["candidates"] == 1
        assert result.per_caller == {"C.caller": (1, 1)}, "a call drawn to its candidates has edges"

    def test_the_nearest_class_still_answers_before_its_superclass(self) -> None:
        index = _index(
            _cls("C", _method("C", "m@a", 1), superclasses=("B",)),
            _cls("B", _method("B", "m@b", 1)),
        )

        assert _one(index, _call("m", 1)) == "C.m@a"

    def test_two_classes_on_one_level_stay_ambiguous(self) -> None:
        index = _index(
            _cls("D", superclasses=("A", "B")),
            _cls("A", _method("A", "m", 1)),
            _cls("B", _method("B", "m", 1)),
        )

        result = resolve_calls([_call("m", 1, caller_class="D")], index)

        assert result.edges == []
        assert result.unresolved == {"ambiguous": 1}

    def test_an_exact_call_outranks_a_candidate_edge_to_the_same_overload(self) -> None:
        index = _index(_cls("C", _method("C", "log@a", 1), _method("C", "log@v", variadic_min=0)))
        sites = [_call("log", 1), _call("log", 3)]

        edges = {e.target_fqn: e.properties for e in resolve_calls(sites, index).edges}

        assert edges["C.log@v"].get("confidence") == 1.0, "log(…3 args) names the variadic one alone"
        assert "candidates" not in edges["C.log@v"]
        assert edges["C.log@a"]["candidates"] == 2

    def test_free_function_overloads_in_scope_are_candidates(self) -> None:
        # The suffixes the plugins write (`_identity.overload_suffix`): the scope groups by what
        # the overloads of one name in one place share, so the fixture uses the producer's form.
        log_int, log_double, log_none = (
            "ns.log" + overload_suffix(types) for types in (("int",), ("double",), ())
        )
        index = _index(scopes={"f.cpp": {"log": [
            MethodInfo(fqn=log_int, arities=frozenset({1})),
            MethodInfo(fqn=log_double, arities=frozenset({1})),
            MethodInfo(fqn=log_none, arities=frozenset({0})),
        ]}})
        site = _call("log", 1, caller_class=None, scope="f.cpp")

        assert sorted(e.target_fqn for e in resolve_calls([site], index).edges) == sorted([log_int, log_double])
        assert _one(index, _call("log", 0, caller_class=None, scope="f.cpp")) == log_none

    def test_the_same_name_from_two_places_in_scope_stays_ambiguous(self) -> None:
        index = _index(scopes={"f.cpp": {"log": [
            MethodInfo(fqn="a.log", arities=frozenset({1})),
            MethodInfo(fqn="b.log", arities=frozenset({1})),
        ]}})

        result = resolve_calls([_call("log", 1, caller_class=None, scope="f.cpp")], index)

        assert (result.edges, result.unresolved) == ([], {"ambiguous": 1})

    def test_control_one_declaration_is_exact_as_before(self) -> None:
        index = _index(_cls("C", _method("C", "post", 1)))

        (edge,) = resolve_calls([_call("post", 1)], index).edges

        assert (edge.target_fqn, edge.properties["confidence"]) == ("C.post", 1.0)
