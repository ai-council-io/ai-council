"""What one reviewer call was about: the units it judged and the rules it was given, by name.

The reviewer names the rule a finding breaks by copying the rule's header (`staging.staged_rule_text`)
into the reply's `rule`. That copy is a CLAIM, and it is read only against the rules the call was
actually given: a name the call was not given — a paraphrase, a rule of another file's set, an
invention — is dropped and logged, never shown, because a finding that names a rule it was not
judged against would send its reader to the wrong rule with the system's authority (defect b23c7fb8).

What it does not do: it does not judge whether the finding really breaks the rule it names — that
is the second pass's question — and it does not match a paraphrase. A name differing from the
header in more than case, spacing or the « » quotes is not the rule.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from review_service.domain.reply import RawFinding
    from review_service.rules_reader import RuleSet

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NamedRule:
    """A rule as a finding names it: its address and its name."""

    fqn: str
    name: str


def fold_rule_name(text: str) -> str:
    """The comparison form of a rule's name: no « » quotes, one space, case folded."""
    return " ".join(text.strip().strip("«»").split()).casefold()


@dataclass(frozen=True)
class CallScope:
    """The units one call judged (``speaks_for``) and the rules it was given, by folded name."""

    speaks_for: tuple[str, ...] = ()
    rules: Mapping[str, NamedRule] = field(default_factory=lambda: MappingProxyType({}))

    def resolve(self, raw: RawFinding) -> RawFinding:
        """*raw* with the rule it names resolved to one the call was given, or with no rule."""
        if not raw.rule_named:
            return raw
        rule = self.rules.get(fold_rule_name(raw.rule_named))
        if rule is None:
            logger.warning(
                "review finding in %s names the rule %r, which its call was not given "
                "(%d rule(s) were) — the finding is kept and shows no rule",
                raw.file_path, raw.rule_named, len(self.rules),
            )
            return replace(raw, rule_named="", violates_fqn="")
        return replace(raw, rule_named=rule.name, violates_fqn=rule.fqn)


def rules_by_name(paths: Iterable[str], rules: Mapping[str, RuleSet]) -> Mapping[str, NamedRule]:
    """The rules a call over *paths* was given, by folded name — the same sets its refs name."""
    named: dict[str, NamedRule] = {}
    for path in paths:
        rule_set = rules.get(path)
        for delivered in (rule_set.rules or ()) if rule_set else ():
            if delivered.name:
                named.setdefault(
                    fold_rule_name(delivered.name),
                    NamedRule(fqn=delivered.identity.fqn, name=delivered.name),
                )
    return MappingProxyType(named)


__all__ = ["CallScope", "NamedRule", "fold_rule_name", "rules_by_name"]
