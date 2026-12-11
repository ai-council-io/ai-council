"""Each seam's builder must reach the REAL implementation when it is configured.

Every one of these three picks between a working implementation and a `Null*`
stub, and until now **nothing anywhere executed any of them** — measured across
`tests/`, zero references to `_build_audit_emitter`, `_build_diagram_validator`
or `_build_apoc_export_trigger`. The servicer's own tests inject fakes, so the
production wiring was covered by nothing at all.

That is not a hypothetical gap; it is the exact mechanism of a shipped defect.
`ticketing-service` reached production with `NullCredentialResolver` wired in its
`main.py` — the phase 1 skeleton default that always answers "no credential". Every
unit test passed, because `test_servicer.py` injected a `FakeResolver`; the
failure surfaced only when a real request crossed the seam and the Settings page
reported NO_CREDENTIAL over a credential that was sitting in the database
(`knowledge/note/e41c77e80af94c99896589a1cb22f873`). Its own lesson asks for
exactly this file:

    a Protocol seam must not reach "done" with only a null/stub impl; the
    production impl must be wired and covered by a test that is NOT the fake seam

## What is asserted, and what is deliberately NOT

The three graph-service seams are **correct today**, and this is not a bug report.
Each Null is chosen only when a named setting is off, and each logs why — the
honest shape for a capability that ships disabled. So the assertion is not "never
return a Null": that would condemn the legitimate degradation and make the gate a
liability.

The assertion is the pair:

    setting OFF  ->  the Null stub          (the declared degradation still works)
    setting ON   ->  the REAL implementation (the half nothing covered)

Only the second could catch the ticketing shape. The first is the control that
keeps the second from being satisfied by a test that simply demands the real
implementation unconditionally.

## Why constructing the real ones here is safe

Checked before writing, not assumed: all three defer their I/O.
`TemporalApocExportTrigger.__init__` stores `_client: Client | None = None` and
connects under a lock on first use; `HttpDiagramValidator.__init__` creates an
`httpx.AsyncClient`, which opens no connection until a request; and
`StateServiceAuditEmitter.__init__` keeps the host string and nothing else. No
network is touched by any assertion below.
"""

from __future__ import annotations

import pytest
from graph_service import main as graph_main
from graph_service.apoc_export import NullApocExportTrigger, TemporalApocExportTrigger
from graph_service.audit import NullAuditEmitter, StateServiceAuditEmitter
from graph_service.diagram_validation import HttpDiagramValidator, NullDiagramValidator


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch):
    """The real settings object the builders read, patched per case.

    Patched on `graph_service.main.settings` — the name the builders actually
    dereference. Patching the config module instead would leave `main`'s own
    reference untouched and every assertion would pass for the wrong reason.
    """
    return graph_main.settings


class TestTheAuditEmitter:
    def test_a_configured_emitter_is_the_real_one(
        self, settings, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The half nothing covered: enabled must REACH StateServiceAuditEmitter."""
        monkeypatch.setattr(settings, "audit_log_enabled", True, raising=False)
        assert isinstance(graph_main._build_audit_emitter(), StateServiceAuditEmitter)

    def test_disabling_it_still_yields_the_declared_stub(
        self, settings, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The control. Without it, a gate demanding the real emitter always would
        pass this file and break the deployment that runs with audit off."""
        monkeypatch.setattr(settings, "audit_log_enabled", False, raising=False)
        assert isinstance(graph_main._build_audit_emitter(), NullAuditEmitter)


class TestTheDiagramValidator:
    def test_a_configured_url_reaches_the_http_validator(
        self, settings, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            settings, "diagram_validator_url", "http://diagram-validator:8080",
            raising=False,
        )
        assert isinstance(graph_main._build_diagram_validator(), HttpDiagramValidator)

    def test_no_url_yields_the_stub_that_stamps_unvalidated(
        self, settings, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """ADR-054's promise: knowledge is never lost when the validator is absent,
        it is stored stamped `unvalidated`. That branch must keep working."""
        monkeypatch.setattr(settings, "diagram_validator_url", "", raising=False)
        assert isinstance(graph_main._build_diagram_validator(), NullDiagramValidator)


class TestTheApocExportTrigger:
    def test_enabled_reaches_the_temporal_trigger(
        self, settings, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "apoc_export_enabled", True, raising=False)
        assert isinstance(
            graph_main._build_apoc_export_trigger(), TemporalApocExportTrigger,
        )

    def test_disabled_yields_the_stub(
        self, settings, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(settings, "apoc_export_enabled", False, raising=False)
        assert isinstance(
            graph_main._build_apoc_export_trigger(), NullApocExportTrigger,
        )


def test_every_null_seam_in_this_service_is_covered_here() -> None:
    """Derived, so a FOURTH seam cannot ship uncovered.

    The three cases above are a list, and a list is what let the ticketing seam
    slip: its resolver was not in anybody's. This reads the service's own modules
    for `Null*` implementations and fails when one appears that this file does not
    name — the population comes from the tree, only the judgement is written here.
    """
    import re
    from pathlib import Path

    # rglob, not `pkgutil.iter_modules`: the first version used that and died on
    # the service's SUBPACKAGES (it yields directories, for which `<name>.py`
    # does not exist) — and it would also have been blind to a Null* seam living
    # in `domain/`, which is most of this service.
    src = Path(graph_main.__file__).parent
    found: set[str] = set()
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        found |= set(re.findall(r"^class (Null[A-Za-z]*)", text, re.M))

    covered = {"NullAuditEmitter", "NullDiagramValidator", "NullApocExportTrigger"}
    assert found, "no Null* seam found at all — the module sweep is not reading the service"
    assert found <= covered, (
        f"a Null* seam has no wiring test here: {sorted(found - covered)}. Add both "
        "cases — configured reaches the real implementation, unconfigured still "
        "yields the stub. A seam covered only by a fake injected into the servicer "
        "is how NullCredentialResolver reached production."
    )
