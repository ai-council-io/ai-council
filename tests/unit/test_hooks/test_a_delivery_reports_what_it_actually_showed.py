"""The renderer says which entries it SHOWED, and at which tier — lever 4, hook side.

`knowledge_delivered` is emitted by the gateway when it BUILDS a response, so it records an
intention. Measured over 1 429 delivery/render pairs: 819 were confirmably shown (57 %), 314
were provably ghosts (21 %), 296 could not be established. A ghost has three ordinary causes
and none of them is exotic — the formatter failed, the render came out empty, or the entry was
demoted to a name the reader never sees as content.

So the tier split has to be reported by the party that PERFORMED it. That is this renderer: it
is the only place in the system where an entry becomes a body, a quote, a name, or nothing, and
it is already running, so the report costs no interpreter start.

WHAT THIS REPORT CANNOT SAY, and it is stated here because the number derived from it is read
as if it could: the client evicts near 10 000 characters, invisibly, after this process has
exited. `whole` and `quoted` are therefore an UPPER BOUND on what a reader saw, not a count of
it. The report is a strictly better instrument than the gateway's intention and still not an
observation of the reader.

WHAT TURNS THESE RED — both run, not asserted from reading:

    delete the `_render_report` call from `main`      5 failed, 4 passed
    ignore `_omissions_that_fit`'s dropped count      2 failed, 7 passed

The four that survive the first revert are the negative controls, which is what a control is
for. The second revert takes the partition test down with the `not_shown` one, and that is not
noise: with the count ignored every omitted entry is reported as NAMED, so the partition still
covers every fqn and the split is wrong about which half. Only the assertion that a reported
name appears in the rendered text separates them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_shared.hook_events import HookEvent
from mcp_server.hook_delivery import file_context
from mcp_server.hook_delivery.file_context import FileContextRequest, ReportAddress

from tests.unit.test_hooks.file_context_route import rendered

HOOKS = Path(__file__).resolve().parents[3] / "scripts/hooks/ai-council-conventions"

PROJECT = "a1000000-0000-4000-8000-000000000001"
SESSION = "11111111-2222-3333-4444-555555555555"
DELIVERY = "0123456789abcdef0123456789abcdef"


class _Renderer:
    """The server's render (HK-1.2) under one channel; the report it brings is written where the hook
    would file it."""

    def __init__(self, request: FileContextRequest, report: Path | None) -> None:
        self.request, self.report = request, report

    def _by_tier(self, entries: list[dict], spent: int) -> tuple[list, list, list]:
        """The tier split as this channel prices it once ``spent`` characters are taken."""
        budget = min(self.request.knowledge_budget, self.request.budget - spent)
        return file_context._by_tier(entries, budget)  # noqa: SLF001


def _load(
    monkeypatch: pytest.MonkeyPatch,  # noqa: ARG001
    *,
    channel: str = "180000",
    total: str | None = None,
    knowledge: str | None = None,
    report: Path | None = None,
    session: str | None = SESSION,
    project: str | None = PROJECT,
) -> _Renderer:
    """The renderer under a given channel; ``total`` and ``knowledge`` narrow the render's ceilings."""
    request = FileContextRequest(
        budget=int(channel), total=int(total or channel),
        knowledge_budget=int(knowledge) if knowledge else FileContextRequest().knowledge_budget,
        reader=ReportAddress(session_id=session or "", project_id=project or ""),
    )
    return _Renderer(request, report)


def _entries(n: int, body: int, *, small: int = 0) -> list[dict]:
    """`n` entries; the first `small` of them are tiny enough to be raised to a whole body.

    The mix is what makes the input discriminating: a payload of uniform 3 000-character
    entries lets every one of them become a quote under a 12 000 budget, and then three of
    the four tiers are empty and any version of the split answers the same.
    """
    return [
        {
            "type": "decision",
            "title": f"entry number {i}",
            "content": "\n".join(
                [f"first line of entry {i}", "second line",
                 "z" * (120 if i < small else body)],
            ),
            "fqn": f"{PROJECT}::knowledge/decision/n{i:032d}",
            "matched_by": [f"anchor{i}.py"],
        }
        for i in range(n)
    ]


def _render(
    module: _Renderer, capsys: pytest.CaptureFixture[str], tmp_path: Path, payload: dict,  # noqa: ARG001
) -> str:
    laid = rendered(payload, module.request)
    if module.report is not None and laid.report is not None:
        module.report.write_text(json.dumps(laid.report))
    return laid.text + "\n" if laid.text else ""


def _tiers(report: Path) -> dict[str, list[str]]:
    body = json.loads(report.read_text())
    payload = body["payload"]
    return {
        key: [fqn for fqn in str(payload[key]).split(",") if fqn]
        for key in ("whole", "quoted", "named", "not_shown")
    }


# --------------------------------------------------------------------------------------
# The partition
# --------------------------------------------------------------------------------------

def test_the_four_tiers_partition_exactly_what_the_payload_carried(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Every entry lands in exactly one tier — no entry lost, none counted twice.

    Read as a difference rather than as a total: `hook_count - sum(the four)` is the residual
    of deliveries no report ever arrived for, so an entry silently missing from all four would
    be filed under "the client never reported", which is a different fact.
    """
    report = tmp_path / "render.json"
    context = _load(monkeypatch, total="4000", knowledge="2000", report=report)
    payload = {"knowledge": _entries(30, 3_000, small=1), "delivery_id": DELIVERY}

    _render(context, capsys, tmp_path, payload)

    tiers = _tiers(report)
    reported = [fqn for key in ("whole", "quoted", "named", "not_shown") for fqn in tiers[key]]
    assert sorted(reported) == sorted(k["fqn"] for k in payload["knowledge"])
    assert len(reported) == len(set(reported)), "an entry was reported at two tiers"
    # The input is one where a wrong version answers differently: one entry is small enough
    # to be a body, a handful of the rest fit the 2 000 knowledge budget in the middle tier, and
    # the names of what is left overflow the 4 000 channel. Every form the render still has is
    # populated, so a split that loses one — or duplicates one — cannot pass by luck. The quote
    # tier stays a key and stays empty: since KC-1.1 the middle tier is named by title and
    # address, and the ingest still reads four tiers as a partition.
    assert all(tiers[key] for key in ("whole", "named", "not_shown")), tiers
    assert tiers["quoted"] == [], "nothing is quoted since KC-1.1"


def test_an_entry_whose_name_did_not_fit_is_not_reported_as_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """`named` means a line the reader can act on; `not_shown` means nothing reached them.

    `_omissions_that_fit` drops names from the END of the list when the channel runs short,
    so the split is positional — but only that function knows how many it dropped, and it
    used to keep the number to itself.
    """
    report = tmp_path / "render.json"
    context = _load(monkeypatch, total="4000", knowledge="2000", report=report)

    out = _render(
        context, capsys, tmp_path,
        {"knowledge": _entries(30, 3_000, small=1), "delivery_id": DELIVERY},
    )

    tiers = _tiers(report)
    assert tiers["not_shown"], "no name was dropped — this input cannot tell the versions apart"
    for fqn in tiers["named"]:
        short = fqn.split("::", 1)[1]
        assert short in out, f"{short} is reported as named and does not appear in the output"
    for fqn in tiers["not_shown"]:
        short = fqn.split("::", 1)[1]
        assert short not in out, f"{short} is reported as unshown and appears in the output"


def test_a_whole_entry_is_reported_whole_and_a_titled_one_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The tiers are read off the same split the reader was given, not recomputed. The middle
    tier — priced as a quote, shown by title and address since KC-1.1 — is reported as named,
    first, because it is printed first."""
    report = tmp_path / "render.json"
    context = _load(monkeypatch, report=report)
    entries = _entries(8, 2_000)

    _render(context, capsys, tmp_path, {"knowledge": entries, "delivery_id": DELIVERY})

    whole, middle, named = context._by_tier(entries, 0)
    tiers = _tiers(report)
    assert middle, "control: the payload must put entries in the middle tier"
    assert tiers["whole"] == [k["fqn"] for k in whole]
    assert tiers["quoted"] == []
    assert tiers["named"] + tiers["not_shown"] == [k["fqn"] for k, _ in middle] + [k["fqn"] for k in named]


# --------------------------------------------------------------------------------------
# The body is one the gateway will accept
# --------------------------------------------------------------------------------------

def test_the_report_is_a_hook_event_body_the_vocabulary_declares(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Keys derived from the vocabulary, not restated here.

    The hook that POSTs this file is fire-and-forget: it gets its 200 whether or not the
    gateway kept anything. A key the route does not declare is dropped by pydantic in
    silence, so the only place this can be caught is here.
    """
    report = tmp_path / "render.json"
    context = _load(monkeypatch, report=report)

    _render(
        context, capsys, tmp_path,
        {"knowledge": _entries(3, 500), "delivery_id": DELIVERY},
    )

    from api_gateway.routes.telemetry import HookEventBody  # noqa: PLC0415

    body = json.loads(report.read_text())
    undeclared = set(body) - set(HookEventBody.model_fields)
    assert not undeclared, (
        f"the report carries {sorted(undeclared)}, which HookEventBody does not declare — "
        "pydantic drops them and the gateway forwards an event without them"
    )
    assert body["event_type"] == HookEvent.KNOWLEDGE_RENDERED.value
    assert body["session_id"] == SESSION
    assert isinstance(body["occurred_at_ms"], int)
    assert set(body["payload"]) == set(HookEvent.KNOWLEDGE_RENDERED.payload_keys)
    assert body["payload"]["project_id"] == PROJECT
    assert body["payload"]["delivery_id"] == DELIVERY


def test_the_report_carries_fqns_the_gateway_can_hash(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Full fqns, prefix included — `safe_identifier` returns "" for anything without `::`.

    Stripping the project prefix for readability is exactly what the renderer does for the
    text it prints, and doing it here would make every identifier unhashable and therefore
    silently dropped at the gateway.
    """
    report = tmp_path / "render.json"
    context = _load(monkeypatch, report=report)

    _render(
        context, capsys, tmp_path,
        {"knowledge": _entries(3, 500), "delivery_id": DELIVERY},
    )

    from ai_council_shared.telemetry.identifiers import safe_identifier  # noqa: PLC0415

    tiers = _tiers(report)
    every = [fqn for key in tiers for fqn in tiers[key]]
    assert every
    for fqn in every:
        assert safe_identifier(fqn), f"{fqn!r} does not survive the gateway's sanitiser"


# --------------------------------------------------------------------------------------
# Negative controls — when NOT to report
# --------------------------------------------------------------------------------------

def test_no_delivery_id_means_no_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """A render with nothing to join to is not a report, it is an orphan row.

    A server predating the delivery id sends no `delivery_id`, and the honest outcome there
    is an unreported residual — never a render event that no delivery can be matched with.
    """
    report = tmp_path / "render.json"
    context = _load(monkeypatch, report=report)

    out = _render(context, capsys, tmp_path, {"knowledge": _entries(3, 500)})

    assert out, "the render itself must be unaffected"
    assert not report.exists()


def test_no_report_path_means_no_file(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """The renderer is also run by hand and by tests; reporting is opt-in per invocation."""
    context = _load(monkeypatch, report=None)

    out = _render(
        context, capsys, tmp_path,
        {"knowledge": _entries(3, 500), "delivery_id": DELIVERY},
    )

    assert out
    assert not list(tmp_path.glob("*.report"))


def test_a_payload_with_no_knowledge_writes_no_report(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
) -> None:
    """Four empty tiers would count as a render that showed nothing, which is a claim.

    A file carrying only conventions had no knowledge to show, and recording it as
    `not_shown: 0, whole: 0` files it beside a delivery the reader dropped.
    """
    report = tmp_path / "render.json"
    context = _load(monkeypatch, report=report)

    _render(
        context, capsys, tmp_path,
        {"conventions": [{"name": "r", "description": "d", "severity": "must"}],
         "delivery_id": DELIVERY},
    )

    assert not report.exists()


def test_a_report_is_not_written_when_the_render_is_empty(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """A render with nothing to say brings no report: nothing was shown."""
    report = tmp_path / "render.json"
    context = _load(monkeypatch, report=report)

    assert _render(context, None, tmp_path, {"delivery_id": DELIVERY}) == ""  # type: ignore[arg-type]

    assert not report.exists()
