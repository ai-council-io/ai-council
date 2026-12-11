"""A default rule can carry path globs, and changing them re-seeds an un-edited copy.

## Why the migration needs no marker of its own

Existing projects hold a seeded copy of every default. The re-sync (ADR-053) refreshes a
copy whose stored `content_hash` still equals the `seeded_content_hash` WE wrote — proof the
operator has not reworded it — and leaves an edited one alone. So a default that moves onto
path scope reaches every existing project through a mechanism that already exists, PROVIDED
the globs are part of the hashed body. If they were not, the seed would rewrite the globs
while the hash still described the old rule, and the next pass would read "unchanged" and
skip a real update.

That is the property pinned here, and it is the whole migration.

## What the shipped set deliberately does NOT do

No default is path-scoped today, and that is a decision rather than an omission. A default
ships to EVERY project of every installation; `scripts/hooks/**` is this repository's layout,
while a customer's Claude Code hooks live under `~/.claude`, outside their repository
entirely. Narrowing a default to that glob would make it undeliverable for them rather than
quieter — so the flip is the owner's call, and the mechanism is what ships.
"""

from __future__ import annotations

from ai_council_shared.content_hash import convention_content_hash
from ai_council_shared.default_conventions import DefaultConvention, load_default_conventions


class TestTheDefinitionCarriesThem:
    def test_a_default_without_globs_is_unchanged(self) -> None:
        """Every rule in the shipped set is one of these, so this is the case that must
        not have moved: an added field must not disturb what already worked."""
        for dc in load_default_conventions():
            assert dc.path_globs == ()

    def test_the_yaml_can_express_them(self) -> None:
        """The parser reads the field; nothing in the shipped file uses it yet."""
        dc = DefaultConvention(
            name="n", description="d", severity="must", category="architecture",
            scope="path", path_globs=("scripts/hooks/**",),
        )

        assert dc.path_globs == ("scripts/hooks/**",)


class TestTheResyncCanSeeThem:
    def test_changing_the_globs_changes_the_body_hash(self) -> None:
        """Which is what makes the migration happen at all: an un-edited copy is
        refreshed precisely when the hash moves."""
        before = convention_content_hash(
            name="n", description="d", severity="must", category="architecture",
            scope="path", binding_conditions=None, path_globs=["scripts/hooks/**"],
        )
        after = convention_content_hash(
            name="n", description="d", severity="must", category="architecture",
            scope="path", binding_conditions=None,
            path_globs=["scripts/hooks/**", "scripts/install-hooks.sh"],
        )

        assert before != after

    def test_the_order_of_the_globs_does_not(self) -> None:
        """A list is a SET of places. Reordering it in the YAML must not report every
        project's copy as edited and re-seed the whole install for nothing."""
        one = convention_content_hash(
            name="n", description="d", severity="must", category="architecture",
            scope="path", binding_conditions=None, path_globs=["a/**", "b/**"],
        )
        two = convention_content_hash(
            name="n", description="d", severity="must", category="architecture",
            scope="path", binding_conditions=None, path_globs=["b/**", "a/**"],
        )

        assert one == two

    def test_a_rule_with_no_globs_hashes_exactly_as_it_did_before_the_field(self) -> None:
        """The load-bearing one, and the reason the key is added CONDITIONALLY.

        An unconditional key would move the hash of every convention ever stored —
        including every seeded default on every installation — and each would then read
        as user-modified on the first deploy carrying this field. The stored value here
        is the digest of the pre-ADR-111 body, recorded so a future refactor of
        `_digest` cannot quietly invalidate every install's defaults.
        """
        # The digest this body produced BEFORE the field existed, recorded rather than
        # recomputed. Comparing two live calls proves only that they agree with each
        # other — which they also do on an implementation that adds the key
        # unconditionally, i.e. on exactly the change that would re-seed every
        # installation's defaults. Measured by mutation: without this literal, that
        # mutation is green.
        pre_adr_111 = "da27c6e56156e9d81187eb7b8eca453ebb096fa7e8671175872d0a7ad1fefa63"

        for globs in (None, []):
            assert convention_content_hash(
                name="n", description="d", severity="must", category="architecture",
                scope="project", binding_conditions=None, path_globs=globs,
            ) == pre_adr_111
