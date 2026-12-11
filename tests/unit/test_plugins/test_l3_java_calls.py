"""Java CALLS edges, through the real L1 and L3 plugins: an edge only where Java's own rules name one target.

Measured on Keycloak, 2026-09-23 (`knowledge/note/873fe9d4fcd24ecf831cb6abc4491496`, defect 1): CALLS
held 10 edges for 73 818 Java methods, and the ego-graph of
`TokenManager.AccessTokenResponseBuilder.build` — which begins by calling
`invokeTokenPostProcessors()` of its own class — was one node and no edges. Every source below is
Java the compiler accepts; each false-edge control is a shape where a guess by method name, by the
only project class with a simple name, or by the last declaration of a variable would draw an edge
the program does not have.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l1_structure.java import JavaStructurePlugin
from ai_council_plugins.l3_metrics.java import JavaMetricsPlugin
from ai_council_shared.edge_provenance import resolve_provenance

_FN = "p::java_function/"


def _analyse(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    paths = []
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        paths.append(path)
    paths.sort()
    l1 = JavaStructurePlugin().analyze_structure(context=AnalysisContext("p", tmp_path, Language.JAVA, paths))
    assert l1 is not None
    l3 = JavaMetricsPlugin().compute_metrics(context=AnalysisContext(
        "p", tmp_path, Language.JAVA, paths, previous_results={"L1_structure": l1},
    ))
    assert l3 is not None
    assert l3.errors == []
    return l3


def _calls(result: AnalysisResult) -> set[tuple[str, str]]:
    return {
        (e.source_fqn.removeprefix(_FN), e.target_fqn.removeprefix(_FN))
        for e in result.edges if e.edge_type == "CALLS"
    }


def _from(result: AnalysisResult, caller: str) -> set[str]:
    return {target for source, target in _calls(result) if source == caller}


def _function(result: AnalysisResult, name: str) -> NodeData:
    return next(n for n in result.nodes if n.label == "Function" and n.fqn == _FN + name)


class TestTheAcceptanceShape:
    def test_a_builder_calling_a_method_of_its_own_nested_class(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/TokenManager.java": """\
package org.keycloak.protocol.oidc;

public class TokenManager {
    public class AccessTokenResponseBuilder {
        public AccessTokenResponse build() {
            invokeTokenPostProcessors();
            return null;
        }

        private void invokeTokenPostProcessors() {}
    }
}
"""})

        builder = "org.keycloak.protocol.oidc.TokenManager.AccessTokenResponseBuilder"
        edge = next(e for e in result.edges if e.edge_type == "CALLS")
        assert (edge.source_fqn, edge.target_fqn) == (
            f"{_FN}{builder}.build", f"{_FN}{builder}.invokeTokenPostProcessors",
        )
        assert edge.properties == {"line": 6, "resolution": "implicit", "confidence": 1.0}
        assert resolve_provenance("CALLS", edge.properties) == "EXTRACTED"


class TestCallsJavaNamesExactly:
    def test_an_inner_class_reaches_a_method_of_its_enclosing_class(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/Outer.java": """\
package app;
public class Outer {
    void helper() {}
    class Inner { void run() { helper(); } }
}
"""})

        assert _from(result, "app.Outer.Inner.run") == {"app.Outer.helper"}

    def test_this_super_and_an_inherited_method(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Base.java": "package app;\npublic class Base { void post() {} void shared() {} }\n",
            "src/app/Child.java": """\
package app;
public class Child extends Base {
    void post() { super.post(); this.shared(); shared(); }
}
""",
        })

        assert _from(result, "app.Child.post") == {"app.Base.post", "app.Base.shared"}
        assert _function(result, "app.Child.post").properties["calls_resolved"] == 3

    def test_a_static_call_through_a_single_type_import(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/util/Strings.java": """\
package app.util;
public final class Strings { public static String trim(String s) { return s; } }
""",
            "src/app/web/Page.java": """\
package app.web;
import app.util.Strings;
public class Page { String title(String raw) { return Strings.trim(raw); } }
""",
        })

        edge = next(e for e in result.edges if e.edge_type == "CALLS")
        assert (edge.target_fqn, edge.properties["resolution"]) == (f"{_FN}app.util.Strings.trim", "static")

    def test_receivers_whose_type_is_written_where_the_call_sees_it(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Session.java": """\
package app;
public class Session { public void close() {} public void flush() {} public void begin() {} }
""",
            "src/app/Repo.java": """\
package app;
import java.io.IOException;
import java.util.List;
public class Repo {
    private Session session;
    void param(Session s) { s.close(); }
    void field() { session.flush(); }
    void local() { Session local = open(); local.begin(); }
    void inferredFromNew() { var fresh = new Session(); fresh.close(); }
    void loop(List<Session> all) { for (Session each : all) { each.flush(); } }
    void cast(Object o) { ((Session) o).begin(); }
    void created() { new Session().close(); }
    void thisField() { this.session.begin(); }
    void typedLambda(List<Session> all) { all.forEach((Session z) -> z.flush()); }
    void pattern(Object o) { if (o instanceof Session h) { h.close(); } }
    Session open() { return null; }
}
""",
        })

        expected = {
            "param": {"app.Session.close"},
            "field": {"app.Session.flush"},
            "local": {"app.Session.begin", "app.Repo.open"},
            "inferredFromNew": {"app.Session.close"},
            "loop": {"app.Session.flush"},
            "cast": {"app.Session.begin"},
            "created": {"app.Session.close"},
            "thisField": {"app.Session.begin"},
            "typedLambda": {"app.Session.flush"},
            "pattern": {"app.Session.close"},
        }
        assert {caller: _from(result, f"app.Repo.{caller}") for caller in expected} == expected

    def test_an_interface_receiver_names_the_interface_method(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Store.java": "package app;\npublic interface Store { void save(); }\n",
            "src/app/Service.java": """\
package app;
public class Service { private Store store; void run() { store.save(); } }
""",
        })

        assert _from(result, "app.Service.run") == {"app.Store.save"}

    def test_static_imports_by_name_and_wholesale(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/util/Checks.java": """\
package app.util;
public class Checks { public static void notNull(Object o) {} public static void notEmpty(String s) {} }
""",
            "src/app/A.java": """\
package app;
import static app.util.Checks.notNull;
public class A { void m(Object o) { notNull(o); } }
""",
            "src/app/B.java": """\
package app;
import static app.util.Checks.*;
public class B { void m(String s) { notEmpty(s); } }
""",
        })

        assert _from(result, "app.A.m") == {"app.util.Checks.notNull"}
        assert _from(result, "app.B.m") == {"app.util.Checks.notEmpty"}

    def test_a_constant_and_an_outer_instance_name_their_types(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Color.java": "package app;\npublic enum Color { RED; public void paint() {} }\n",
            "src/app/Outer.java": """\
package app;
public class Outer {
    void go() {}
    class Inner {
        void go() {}
        void outer() { Outer.this.go(); }
        void own() { go(); }
        void constant() { Color.RED.paint(); }
    }
}
""",
        })

        assert _from(result, "app.Outer.Inner.outer") == {"app.Outer.go"}
        assert _from(result, "app.Outer.Inner.own") == {"app.Outer.Inner.go"}
        assert _from(result, "app.Outer.Inner.constant") == {"app.Color.paint"}

    def test_a_constructor_body_is_read_for_calls_and_for_complexity(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/app/A.java": """\
package app;
public class A {
    A(int x) { if (x > 0) { init(); } }
    void init() {}
}
"""})

        assert _from(result, "app.A.A") == {"app.A.init"}
        assert _function(result, "app.A.A").properties["cyclomatic_complexity"] == 2, (
            "a constructor's body is a constructor_body, not a block"
        )


class TestChains:
    """`a.b().c()`: the receiver of `c` is what `b` is declared to return — written in the source,
    in `b`'s declaration. Measured on Keycloak: 130 584 of 529 597 call sites have a call as their
    receiver, 88 % of every site whose receiver was unknown before chains were read."""

    _MODEL = {
        "src/app/Realm.java": "package app;\npublic interface Realm { String getName(); }\n",
        "src/app/Context.java": "package app;\npublic interface Context { Realm getRealm(); }\n",
        "src/app/Session.java": """\
package app;
import java.util.Optional;
public interface Session {
    Context getContext();
    Optional<Realm> findRealm();
    <T> T provider(Class<T> type);
}
""",
    }

    def test_a_chain_resolves_through_each_declared_return_type(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {**self._MODEL, "src/app/Page.java": """\
package app;
public class Page {
    private Session session;
    String realmName() { return session.getContext().getRealm().getName(); }
}
"""})

        assert _from(result, "app.Page.realmName") == {
            "app.Session.getContext", "app.Context.getRealm", "app.Realm.getName",
        }
        chained = {e.target_fqn: e.properties["resolution"] for e in result.edges if e.edge_type == "CALLS"}
        assert chained[f"{_FN}app.Realm.getName"] == "typed"

    def test_a_generic_or_library_return_type_ends_the_chain(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {**self._MODEL, "src/app/Page.java": """\
package app;
public class Page {
    private Session session;
    String viaOptional() { return session.findRealm().get().getName(); }
    String viaTypeParameter() { return session.provider(Realm.class).getName(); }
}
"""})

        assert _from(result, "app.Page.viaOptional") == {"app.Session.findRealm"}
        assert _from(result, "app.Page.viaTypeParameter") == {"app.Session.provider"}

    def test_a_method_type_parameter_named_like_a_project_class_ends_the_chain(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {**self._MODEL, "src/app/Locator.java": """\
package app;
public class Locator {
    public <Realm> Realm lookup(String key) { return null; }
    String name() { return lookup("x").getName(); }
}
"""})

        assert _from(result, "app.Locator.name") == {"app.Locator.lookup"}

    def test_overloads_of_one_arity_returning_different_types_end_the_chain(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/A.java": "package app;\npublic class A { public void go() {} }\n",
            "src/app/B.java": "package app;\npublic class B { public void go() {} }\n",
            "src/app/Maker.java": """\
package app;
public class Maker {
    public A make(String name) { return null; }
    public B make(int id) { return null; }
    public A make() { return null; }
}
""",
            "src/app/User.java": """\
package app;
public class User {
    private Maker maker;
    void byName() { maker.make("x").go(); }
    void noArgs() { maker.make().go(); }
}
""",
        })

        # Each overload is its own node (node identity, 2026-10-01): make(String) and make(int) both
        # take one argument, so the call is drawn to both — and since they return different types,
        # what the call returns is unknown and the chain ends there.
        makes = {
            n.properties["signature"]: n.fqn.removeprefix(_FN) for n in result.nodes
            if n.label == "Function" and n.fqn.startswith(f"{_FN}app.Maker.make")
        }
        assert _from(result, "app.User.byName") == {makes["make(String name)"], makes["make(int id)"]}
        assert _from(result, "app.User.noArgs") == {makes["make()"], "app.A.go"}, "control: one overload of arity 0"


class TestNothingIsGuessed:
    def test_a_library_superclass_is_asked_before_a_project_interface(self, tmp_path: Path) -> None:
        """`class Job extends Thread implements Task`: javac names `Thread.run` when Thread declares it,
        and the project cannot tell whether it does — so `Task.run` is not the answer either."""
        result = _analyse(tmp_path, {
            "src/app/Task.java": "package app;\npublic interface Task { void run(); void done(); }\n",
            "src/app/Job.java": (
                "package app;\npublic abstract class Job extends Thread implements Task {\n"
                "    void go() { run(); done(); }\n}\n"
            ),
        })

        assert _from(result, "app.Job.go") == set()
        assert result.metadata["calls"]["unresolved"] == {"library": 2}

    def test_control_a_library_interface_leaves_the_project_interface_answering(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Task.java": "package app;\npublic interface Task { void done(); }\n",
            "src/app/Job.java": (
                "package app;\npublic abstract class Job implements Runnable, Task {\n    void go() { done(); }\n}\n"
            ),
        })

        assert _from(result, "app.Job.go") == {"app.Task.done"}

    def test_a_receiver_of_a_library_type_draws_no_edge_to_a_project_method_of_that_name(
        self, tmp_path: Path,
    ) -> None:
        result = _analyse(tmp_path, {
            "src/app/Pool.java": "package app;\npublic class Pool { public void close() {} }\n",
            "src/app/User.java": """\
package app;
import java.io.Closeable;
public class User { void m(Closeable c) { c.close(); } }
""",
        })

        assert _from(result, "app.User.m") == set()
        assert result.metadata["calls"]["unresolved"] == {"library": 1}

    def test_a_type_nobody_wrote_draws_no_edge(self, tmp_path: Path) -> None:
        """`var p = factory.make()` names no type; the chain `factory.make().close()` does — in the
        declaration of `make` — and resolves (see TestChains)."""
        result = _analyse(tmp_path, {
            "src/app/Pool.java": "package app;\npublic class Pool { public void close() {} }\n",
            "src/app/Factory.java": "package app;\npublic class Factory { public Pool make() { return null; } }\n",
            "src/app/User.java": """\
package app;
public class User {
    private Factory factory;
    void inferred() { var p = factory.make(); p.close(); }
}
""",
        })

        assert _from(result, "app.User.inferred") == {"app.Factory.make"}, "control: the typed field resolves"

    def test_an_untyped_lambda_parameter_hides_a_field_of_the_same_name(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Pool.java": "package app;\npublic class Pool { public void close() {} }\n",
            "src/app/User.java": """\
package app;
import java.util.List;
public class User {
    private Pool y;
    void m(List<Object> list) { list.forEach(y -> y.close()); }
    void control() { y.close(); }
}
""",
        })

        assert _from(result, "app.User.m") == set()
        assert _from(result, "app.User.control") == {"app.Pool.close"}

    def test_a_name_declared_twice_with_two_types_is_resolved_at_neither_use(self, tmp_path: Path) -> None:
        """The core keeps one type per name per method. Two loops declaring `x` differently would let
        the last declaration answer for the first loop's call — so neither is resolved."""
        result = _analyse(tmp_path, {
            "src/app/A.java": "package app;\npublic class A { public void run() {} }\n",
            "src/app/B.java": "package app;\npublic class B { public void run() {} }\n",
            "src/app/User.java": """\
package app;
import java.util.List;
public class User {
    void m(List<A> as, List<B> bs) {
        for (A x : as) { x.run(); }
        for (B x : bs) { x.run(); }
    }
}
""",
        })

        assert _from(result, "app.User.m") == set()

    def test_a_library_base_may_declare_what_an_enclosing_class_declares(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/app/Outer.java": """\
package app;
import org.lib.Base;
public class Outer {
    void refresh() {}
    class Inner extends Base { void m() { refresh(); } }
    class Plain { void m() { refresh(); } }
}
"""})

        assert _from(result, "app.Outer.Inner.m") == set()
        assert _from(result, "app.Outer.Plain.m") == {"app.Outer.refresh"}, "control: no foreign base"

    def test_a_member_imported_by_name_from_a_library_hides_a_project_one(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/util/Util.java": "package app.util;\npublic class Util { public static void helper() {} }\n",
            "src/app/A.java": """\
package app;
import static org.lib.Util.helper;
import static app.util.Util.*;
public class A { void m() { helper(); } }
""",
        })

        assert _from(result, "app.A.m") == set()

    def test_a_library_imported_wholesale_beside_a_project_class_is_ambiguous(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/util/Checks.java": """\
package app.util;
public class Checks { public static void notNull(Object o) {} }
""",
            "src/app/T.java": """\
package app;
import static org.junit.Assert.*;
import static app.util.Checks.*;
public class T { void m(Object o) { notNull(o); } }
""",
        })

        assert _from(result, "app.T.m") == set()
        assert result.metadata["calls"]["unresolved"] == {"ambiguous": 1}

    def test_a_library_type_imported_by_name_hides_a_project_class_of_that_name(self, tmp_path: Path) -> None:
        """JLS 6.4.1: a single-type import shadows a type of the same name in the file's own package."""
        result = _analyse(tmp_path, {
            "src/app/web/Session.java": "package app.web;\npublic class Session { public void close() {} }\n",
            "src/app/web/Page.java": """\
package app.web;
import org.hibernate.Session;
public class Page { void m(Session s) { s.close(); } }
""",
            "src/app/web/Other.java": "package app.web;\npublic class Other { void m(Session s) { s.close(); } }\n",
        })

        assert _from(result, "app.web.Page.m") == set()
        assert _from(result, "app.web.Other.m") == {"app.web.Session.close"}, "control: no import, the package's class"

    def test_the_only_project_class_of_a_simple_name_is_not_taken_without_an_import(self, tmp_path: Path) -> None:
        """The loose rule INHERITS uses — the one project class called Session — would pick
        app.other.Session here; Java picks whatever `org.hibernate.*` provides."""
        result = _analyse(tmp_path, {
            "src/app/other/Session.java": "package app.other;\npublic class Session { public void close() {} }\n",
            "src/app/web/Page.java": """\
package app.web;
import org.hibernate.*;
public class Page { void m(Session s) { s.close(); } }
""",
        })

        assert _from(result, "app.web.Page.m") == set()

    def test_two_packages_imported_wholesale_with_one_class_name_are_ambiguous(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/a/Util.java": "package app.a;\npublic class Util { public static void go() {} }\n",
            "src/app/b/Util.java": "package app.b;\npublic class Util { public static void go() {} }\n",
            "src/app/C.java": """\
package app;
import app.a.*;
import app.b.*;
public class C { void m() { Util.go(); } }
""",
        })

        assert _from(result, "app.C.m") == set()

    def test_a_type_parameter_hides_a_project_class_of_the_same_name(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {
            "src/app/Session.java": "package app;\npublic class Session { public void close() {} }\n",
            "src/app/Box.java": "package app;\npublic class Box<Session> { void m(Session s) { s.close(); } }\n",
        })

        assert _from(result, "app.Box.m") == set()

    def test_calls_in_anonymous_and_local_class_bodies_are_not_the_enclosing_methods(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/app/A.java": """\
package app;
public class A {
    void helper() {}
    void m() {
        Runnable r = new Runnable() { public void run() { helper(); } };
        class Local { void q() { helper(); } }
    }
}
"""})

        assert _from(result, "app.A.m") == set()
        assert _function(result, "app.A.m").properties["call_sites"] == 0

    def test_a_member_of_the_root_type_is_never_the_enclosing_classes(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/app/Outer.java": """\
package app;
public class Outer {
    public String toString() { return ""; }
    class Inner { String m() { return toString(); } }
}
"""})

        assert _from(result, "app.Outer.Inner.m") == set()


class TestTheCountsSayWhatWasLeftOut:
    def test_each_method_carries_its_sites_and_how_many_became_edges(self, tmp_path: Path) -> None:
        result = _analyse(tmp_path, {"src/app/A.java": """\
package app;
import java.util.List;
public class A {
    void helper() {}
    void m(String s, List<A> all) { helper(); s.trim(); factory().make().go(); all.forEach(x -> x.idle()); }
    Object factory() { return null; }
    void idle() {}
}
"""})

        m = _function(result, "app.A.m").properties
        idle = _function(result, "app.A.idle").properties
        assert (m["call_sites"], m["calls_resolved"]) == (7, 2)
        assert (idle["call_sites"], idle["calls_resolved"]) == (0, 0)
        assert result.metadata["calls"] == {
            "sites": 7, "resolved": 2, "candidates": 0, "unresolved": {"library": 3, "unknown_receiver": 2},
        }, (
            "s.trim(), all.forEach() and make() on the Object factory() returns leave the project; what "
            "a library call returns is unknown (go()), and so is an untyped lambda parameter (x.idle())"
        )


@pytest.mark.parametrize("source", [
    "package app;\npublic class A { void m() { } }\n",
    "package app;\npublic interface I { void m(); }\n",
])
def test_a_method_without_calls_reads_zero_of_zero(tmp_path: Path, source: str) -> None:
    result = _analyse(tmp_path, {"src/app/X.java": source})

    props = next(n for n in result.nodes if n.label == "Function").properties
    assert (props["call_sites"], props["calls_resolved"]) == (0, 0)
