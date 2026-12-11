"""A review finding names the PROJECT rule it breaks, and only a rule its call was given (b23c7fb8).

Measured 2026-11-03 on keycloak: a finding Blocked a change for breaking a project MUST, and its
`rule` read `missing-permission-check` — the reviewer's own label, equal to its category. The
screen promised "checked against your project's rules" and nothing on it could say which. The
cause, read in code 2026-11-18: the reviewer had no field for a project rule at all, and the rules
reached its prompt as bare bodies, so it could not have named one.

The road now, end to end, every hop pinned here:

    staged rule file   «<name>» + body                    (staging.staged_rule_text)
    reviewer schema    `rule`, optional                    (agent_job_contract)
    reply reader       RawFinding.rule_named               (domain.reply)
    the run            resolved against THE CALL's rules   (domain.call_scope)
    node / wire        violates_fqn, violates_name         (authored, servicer)

The resolution is the part a wrong version gets wrong silently: a name the call was not given is a
claim nothing vouches for, and showing it would send a reader to the wrong rule.
"""

from __future__ import annotations

from ai_council_shared.agent_job_contract import (
    REVIEW_FINDING_FIELDS,
    REVIEW_INSTRUCTION,
    review_output_schema,
)
from ai_council_shared.severity import Severity
from ai_council_shared.staging import staged_rule_name, staged_rule_text
from review_service.domain.call_scope import CallScope, rules_by_name
from review_service.domain.finding import ReviewFinding
from review_service.domain.reply import ReadReply, read_findings
from review_service.domain.run import _findings_of
from review_service.domain.unit_identity import RuleIdentity
from review_service.rules_reader import DeliveredRule, RuleSet, _judge
from review_service.servicer import _finding_to_proto

RULE = "Every path that returns an object applies the same permission check"
FQN = "p1::convention/every-path-that-returns-an-object"
OTHER = "Cache and derived copy: publication is atomic"


def _item(**over: str) -> dict[str, str]:
    base = {
        REVIEW_FINDING_FIELDS["title"]: "members/count skips the permission check",
        REVIEW_FINDING_FIELDS["file_path"]: "services/x/Members.java",
        REVIEW_FINDING_FIELDS["fragment"]: "return count(group);",
        REVIEW_FINDING_FIELDS["comment"]: "the count is returned to any caller",
        REVIEW_FINDING_FIELDS["category"]: "missing-permission-check",
        REVIEW_FINDING_FIELDS["severity"]: "high",
    }
    base.update(over)
    return base


def _rules(*named: tuple[str, str]) -> dict[str, RuleSet]:
    delivered = tuple(
        DeliveredRule(identity=RuleIdentity(fqn=fqn, content_hash="h"), text="body", name=name)
        for name, fqn in named
    )
    return {"services/x/Members.java": RuleSet(path="services/x/Members.java", rules=delivered)}


def _findings(rule_said: str, rules: dict[str, RuleSet]) -> ReviewFinding:
    read = read_findings([_item(**{REVIEW_FINDING_FIELDS["rule"]: rule_said})])
    scope = CallScope(speaks_for=("services/x/Members.java",),
                      rules=rules_by_name(["services/x/Members.java"], rules))
    [finding] = _findings_of(read, hunks=[], anchors=[], call=scope)
    return finding


# --- the reviewer is asked, and can answer -----------------------------------------------


def test_the_staged_rule_is_headed_by_its_name() -> None:
    assert staged_rule_text(RULE, "body").startswith(f"«{RULE}»\n\nbody")


def test_a_rule_staged_before_the_header_existed_is_never_reused() -> None:
    """The staged name carries the format, so a body-only file of the same rule is not read."""
    import hashlib  # noqa: PLC0415

    body_only = hashlib.sha256(f"{FQN}@h".encode()).hexdigest()[:32] + ".md"
    assert staged_rule_name(FQN, "h") != body_only


def test_the_schema_offers_rule_and_does_not_demand_it() -> None:
    item = review_output_schema()["properties"]["findings"]["items"]
    assert REVIEW_FINDING_FIELDS["rule"] in item["properties"]
    assert REVIEW_FINDING_FIELDS["rule"] not in item["required"]


def test_the_instruction_says_how_to_name_a_rule() -> None:
    assert f"`{REVIEW_FINDING_FIELDS['rule']}`" in REVIEW_INSTRUCTION
    assert "«" in REVIEW_INSTRUCTION


def test_the_rule_reader_keeps_the_rule_s_name() -> None:
    judged = _judge({"fqn": FQN, "content_hash": "h", "description": "body", "name": RULE})
    assert isinstance(judged, DeliveredRule) and judged.name == RULE


# --- the run resolves the name against the call's rules ----------------------------------


def test_a_rule_the_call_was_given_is_named_on_the_finding() -> None:
    finding = _findings(f"«{RULE.upper()}»", _rules((RULE, FQN)))

    assert finding.violates_fqn == FQN
    assert finding.violates_name == RULE, "the rule's own spelling, not the reviewer's copy"
    assert finding.rule == "missing-permission-check", "the kind is untouched — it is the identity"


def test_a_rule_the_call_was_not_given_is_dropped() -> None:
    """The discriminating input: a real rule of the project, but not one of THIS call's rules."""
    finding = _findings(OTHER, _rules((RULE, FQN)))

    assert (finding.violates_fqn, finding.violates_name) == ("", "")


def test_a_finding_on_no_rule_names_none() -> None:
    finding = _findings("", _rules((RULE, FQN)))

    assert (finding.violates_fqn, finding.violates_name) == ("", "")


def test_the_wire_carries_the_rule() -> None:
    finding = _findings(RULE, _rules((RULE, FQN)))
    on_wire = _finding_to_proto(finding)

    assert (on_wire.violates_fqn, on_wire.violates_name) == (FQN, RULE)


def test_an_unread_rule_set_gives_the_call_no_rules() -> None:
    """A set that could not be read (`rules is None`) names nothing, rather than crashing."""
    unread = {"a.py": RuleSet(path="a.py", rules=None, reason="graph down")}
    assert dict(rules_by_name(["a.py"], unread)) == {}


def test_the_reply_reader_reads_the_name_as_stated() -> None:
    reply = ReadReply(findings=(), dropped={}, over_ceiling=0)
    assert reply.findings == ()
    [raw] = read_findings([_item(**{REVIEW_FINDING_FIELDS["rule"]: f"  {RULE} "})]).findings
    assert raw.rule_named == RULE
    assert raw.severity is Severity.HIGH
