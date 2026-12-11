"""A rule can name a path that no node in the graph carries.

## The gap this closes, measured

`bind_convention` materialises `APPLIES_TO` edges against base `:Entity` nodes, so a rule
bound by conditions can only reach a file the graph already knows. Measured over 200 commits
of this repository (`knowledge/decision/e29b77d4651b4d01a4e4c59d37c8ddb7`):

    29.4% of changed files are NEW
    32.7% of those match at least one live entity rule  (control: 34.1% over tracked files)
    -> 9.6% of changed files silently get no applicable rule, and 14 of the 21 rules are MUST

"Silently" is the word that makes it a defect rather than a limit: a file with no rules and a
file whose rules could not be found produce the same empty answer.

A path glob is matched against the REQUEST PATH — a string — so it needs no entity, no FQN
and no layer. That is why it reaches a file about to be created, and also why it can never
re-open `Convention delivery: widen the entity end, never the convention end`: there is no
entity end to widen.

## Why the matcher is one function with its own test

Three surfaces deliver it (`context-for-path`, `check_conventions_before_editing`,
`brief_me_on`) and two more validate it (MCP `create_convention`, the gateway). Five
implementations of "does this path match" would drift, and the drift would be invisible: a
rule that binds in the editor and not in delivery looks like a rule nobody wrote.
"""

from __future__ import annotations

import pytest
from ai_council_shared.pattern_matching import path_matches_globs


class TestWhatAGlobReaches:
    @pytest.mark.parametrize(
        ("path", "glob"),
        [
            ("scripts/hooks/ai-council-conventions/context.sh", "scripts/hooks/**"),
            ("scripts/hooks/deep/nested/thing.sh", "scripts/hooks/**"),
            ("ui/src/pages/QualityPage.tsx", "ui/src/**/*.tsx"),
            ("services/api-gateway/src/api_gateway/main.py", "services/*/src/**"),
            ("docs/adr.md", "docs/*.md"),
        ],
    )
    def test_a_matching_path_is_reached(self, path: str, glob: str) -> None:
        assert path_matches_globs(path, [glob]) is True

    @pytest.mark.parametrize(
        ("path", "glob"),
        [
            # `*` stops at a separator — otherwise `docs/*.md` would claim every
            # markdown file in the tree and an author would have no way to say
            # "this directory only".
            ("docs/adr/nested.md", "docs/*.md"),
            ("scripts/install.sh", "scripts/hooks/**"),
            ("ui/src/pages/QualityPage.ts", "ui/src/**/*.tsx"),
        ],
    )
    def test_a_non_matching_path_is_not(self, path: str, glob: str) -> None:
        assert path_matches_globs(path, [glob]) is False

    def test_any_glob_is_enough(self) -> None:
        """The list is a disjunction: a rule about hooks names the shell scripts AND the
        installer that registers them, and either one applying is the whole point."""
        globs = ["scripts/hooks/**", "scripts/install-hooks.sh"]

        assert path_matches_globs("scripts/install-hooks.sh", globs) is True
        assert path_matches_globs("scripts/hooks/common.sh", globs) is True


class TestWhatItRefusesToReach:
    def test_no_globs_reaches_nothing(self) -> None:
        """A path rule with an empty list is INERT, not universal. Reading it as "matches
        everything" would turn a half-finished rule into a project-wide MUST on every file
        — the loudest possible failure for the smallest possible mistake."""
        assert path_matches_globs("anything/at/all.py", []) is False

    def test_an_empty_path_matches_nothing(self) -> None:
        """A caller that could not resolve a path must not be handed every path rule."""
        assert path_matches_globs("", ["**"]) is False

    def test_a_broken_glob_is_skipped_and_does_not_take_the_rule_with_it(self) -> None:
        """One unusable pattern must not silence the ones beside it. The failure direction
        is deliberate: too FEW rules delivered from a broken glob is a missing rule the
        author can see in the editor, while an exception here takes down delivery for the
        whole file."""
        assert path_matches_globs("src/a.py", ["[unclosed", "src/**"]) is True
        assert path_matches_globs("src/a.py", ["[unclosed"]) is False


class TestTheShapeItIsMatchedAgainst:
    def test_a_leading_slash_does_not_decide_the_answer(self) -> None:
        """Callers disagree about the leading slash — the hook sends a repo-relative path,
        a diff sends `a/…`-stripped, the gateway sometimes forwards what the client typed.
        A rule that works in one caller and not another is worse than no rule."""
        assert path_matches_globs("/ui/src/App.tsx", ["ui/src/**"]) is True
        assert path_matches_globs("ui/src/App.tsx", ["ui/src/**"]) is True

    def test_the_glob_is_anchored_at_both_ends(self) -> None:
        """Without anchoring, `docs/*.md` would match `other/docs/x.md` and an author
        naming one directory would silently govern every directory of that name."""
        assert path_matches_globs("other/docs/x.md", ["docs/*.md"]) is False
