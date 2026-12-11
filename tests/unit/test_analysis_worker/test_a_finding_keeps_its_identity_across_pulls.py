"""An external finding's FQN must name the FINDING, never its place in the batch.

The scheme this replaces was ``finding/<source>/<unit>/<enumerate index>``: a
finding's identity was "the Nth issue this pull happened to return". Fixing one
issue upstream renumbered every finding after it, so the node at a given FQN
silently became a different finding.

The headline test here is deliberately the one a byte-identical re-pull CANNOT
provide: with the same batch in the same order, the index scheme and a stable
scheme are indistinguishable. The discriminating input is the same finding
sitting at a DIFFERENT position.
"""

from __future__ import annotations

from ai_council_plugins.providers import (
    Finding,
    FindingCategory,
    Measure,
    Severity,
    SourceInfo,
    SourceKind,
)
from analysis_worker.external_findings import build_external_graph_data

_SRC = SourceInfo(
    source_id="sonarqube",
    name="SonarQube",
    kind=SourceKind.EXTERNAL,
    edition="community",
    url="http://s:9000",
)
_PID = "proj"


def _finding(
    *,
    source_key: str | None = None,
    rule_id: str = "python:S1481",
    file_path: str | None = "src/a.py",
    line: int | None = 7,
    hash_: str | None = "abc123",
) -> Finding:
    return Finding(
        source="sonarqube",
        rule_id=rule_id,
        severity=Severity.LOW,
        category=FindingCategory.CODE_SMELL,
        message="unused variable",
        file_path=file_path,
        line=line,
        hash=hash_,
        source_key=source_key,
    )


def _finding_fqns(findings: list[Finding], scan_unit: str = "") -> list[str]:
    nodes, _ = build_external_graph_data(
        _PID, _SRC, findings, [], scan_unit=scan_unit)
    return [n.fqn for n in nodes if n.label == "Finding"]


def _noise(n: int) -> list[Finding]:
    """Unrelated findings, each distinct, standing in for the rest of a pull."""
    return [
        _finding(source_key=f"NOISE-{i}", file_path=f"src/n{i}.py", hash_=f"h{i}")
        for i in range(n)
    ]


# --- the discriminating input: same finding, different position ---------------


def test_a_finding_keeps_its_fqn_when_the_batch_around_it_changes() -> None:
    """The whole point. Under the index scheme these two FQNs differ."""
    subject = _finding(source_key="AY-STABLE-KEY")

    alone = _finding_fqns([subject])
    after_three_others = _finding_fqns([*_noise(3), subject])

    assert alone[0] == after_three_others[-1], (
        "a finding's identity moved because unrelated findings were pulled "
        "before it — that is the batch ordinal, not the finding"
    )


def test_identity_survives_a_position_change_without_any_vendor_key() -> None:
    """A source with no stable id of its own still must not key on position.

    SonarQube supplies one; a future provider may not, and the fallback is the
    half that a vendor-key-only fix would leave positional.
    """
    subject = _finding(source_key=None, file_path="src/only.py", hash_="zz")

    alone = _finding_fqns([subject])
    after_three_others = _finding_fqns([*_noise(3), subject])

    assert alone[0] == after_three_others[-1]


def test_the_line_number_is_not_part_of_the_identity() -> None:
    """An edit ABOVE a finding shifts its line while the finding is unchanged.

    SonarQube's own ``hash`` is the line-content anchor it tracks issues by, so
    identity follows the hash and never the line. Without a hash there is
    nothing else to hold on to — that case is covered below and states its limit.
    """
    before = _finding(source_key=None, line=7, hash_="same-line-content")
    after = _finding(source_key=None, line=94, hash_="same-line-content")

    assert _finding_fqns([before]) == _finding_fqns([after])


# --- positive controls: the derivation must still SEE the findings -----------


def test_two_genuinely_different_findings_never_share_an_fqn() -> None:
    """Without this, a scheme that returned one constant would pass every test
    above — and would collapse a whole pull into a single node."""
    findings = [
        _finding(source_key=None, rule_id="python:S1", file_path="a.py", hash_="h1"),
        _finding(source_key=None, rule_id="python:S2", file_path="a.py", hash_="h1"),
        _finding(source_key=None, rule_id="python:S1", file_path="b.py", hash_="h1"),
        _finding(source_key=None, rule_id="python:S1", file_path="a.py", hash_="h2"),
    ]
    fqns = _finding_fqns(findings)
    assert len(set(fqns)) == len(findings)


def test_repeated_identical_findings_stay_distinct_nodes() -> None:
    """Two identical unused-variable lines in one file are two findings.

    They share rule, file and line hash, so the only thing left to separate them
    is an occurrence number — scoped to THEIR OWN group, never to the batch, so
    a finding appearing elsewhere cannot renumber them.
    """
    twins = [_finding(source_key=None, hash_="identical")] * 2
    fqns = _finding_fqns(twins)
    assert len(set(fqns)) == 2

    # ... and the pair is unmoved by unrelated findings arriving before it.
    with_noise = _finding_fqns([*_noise(2), *twins])
    assert set(fqns) == set(with_noise[2:])


def test_a_different_vendor_key_is_a_different_finding() -> None:
    assert _finding_fqns([_finding(source_key="A")]) != _finding_fqns(
        [_finding(source_key="B")])


# --- the vendor key is untrusted input --------------------------------------


def test_a_vendor_key_that_would_break_the_fqn_structure_falls_back() -> None:
    """FQN segments are parsed (graph_service.domain.search strips repo
    segments by splitting on '/'), so a key carrying a separator may not be
    pasted in raw. Sanitising it instead would MERGE two distinct keys, so the
    fallback is the content digest — which keeps them apart."""
    slashed = _finding_fqns([_finding(source_key="a/b")])[0]
    other = _finding_fqns([_finding(source_key="a-b", file_path="src/z.py")])[0]

    assert "/a/b" not in slashed
    assert slashed.count("/") == other.count("/"), (
        "an unsafe key changed the FQN's segment count, so path-segment "
        "parsers would read it as a different shape of FQN"
    )


def test_two_unsafe_vendor_keys_do_not_collapse_into_one_finding() -> None:
    """The reason sanitising was rejected: 'a/b' and 'a b' both sanitise to
    'a-b'. The digest keeps them apart because it reads the finding, not the key."""
    first = _finding_fqns([_finding(source_key="a/b", file_path="x.py", hash_="h1")])
    second = _finding_fqns([_finding(source_key="a b", file_path="y.py", hash_="h2")])
    assert first != second


def test_a_vendor_key_cannot_squat_on_a_digest_identity() -> None:
    """The vendor key is UNTRUSTED input that lands in an FQN.

    A source whose issue keys an attacker influences must not be able to mint a
    key that collides with another finding's content-derived identity. The two
    tiers live in disjoint prefixes (``k-`` and ``c-``), so a key shaped exactly
    like a digest is still addressed as a key.
    """
    victim = _finding(source_key=None, file_path="victim.py", hash_="h-victim")
    victim_fqn = _finding_fqns([victim])[0]
    stolen_segment = victim_fqn.rsplit("/", 1)[1]
    assert stolen_segment.startswith("c-")

    squatter = _finding_fqns(
        [_finding(source_key=stolen_segment, file_path="attacker.py")])[0]
    assert squatter != victim_fqn
    assert squatter.rsplit("/", 1)[1].startswith("k-")


# --- measures carry the same duty -------------------------------------------


def test_a_measure_is_named_by_its_metric_not_its_position() -> None:
    ncloc = Measure(source="sonarqube", metric_key="ncloc", value="42")
    coverage = Measure(source="sonarqube", metric_key="coverage", value="0")

    def _measure_fqns(measures: list[Measure]) -> list[str]:
        nodes, _ = build_external_graph_data(_PID, _SRC, [], measures)
        return [n.fqn for n in nodes if n.label == "Measure"]

    assert _measure_fqns([ncloc])[0] == _measure_fqns([coverage, ncloc])[1]


def test_per_file_measures_of_one_metric_stay_distinct() -> None:
    measures = [
        Measure(source="sonarqube", metric_key="ncloc", value="1", file_path="a.py"),
        Measure(source="sonarqube", metric_key="ncloc", value="2", file_path="b.py"),
        Measure(source="sonarqube", metric_key="ncloc", value="3"),  # project root
    ]
    nodes, _ = build_external_graph_data(_PID, _SRC, [], measures)
    fqns = [n.fqn for n in nodes if n.label == "Measure"]
    assert len(set(fqns)) == 3


# --- the unit segment keeps doing its job -----------------------------------


def test_the_scan_unit_still_separates_two_repos() -> None:
    """ADR-046's half of the identity must survive this change: the same vendor
    key CAN legitimately repeat across two SonarQube projects."""
    same_key = _finding(source_key="AY-SHARED")
    api = set(_finding_fqns([same_key], scan_unit="api"))
    web = set(_finding_fqns([same_key], scan_unit="web"))
    assert api.isdisjoint(web)
