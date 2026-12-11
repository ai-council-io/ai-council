"""Per-project smell exclusions read out of ADR-035 project settings.

The section is hand-editable JSON that reaches us as a string over gRPC, so every
test here is about a shape a human (or an older UI) can plausibly produce: the
parser must degrade to "nothing excluded" instead of failing the analysis.
"""

from __future__ import annotations

import json

from ai_council_shared.smell_exclusions import (
    SMELL_EXCLUSIONS_SETTINGS_KEY,
    parse_smell_exclusions,
)


def _settings(paths: object) -> str:
    return json.dumps({SMELL_EXCLUSIONS_SETTINGS_KEY: {"paths": paths}})


class TestParseSmellExclusions:
    def test_absent_section_yields_nothing(self) -> None:
        assert parse_smell_exclusions("") == ()
        assert parse_smell_exclusions("{}") == ()
        assert parse_smell_exclusions(json.dumps({"precommit": {}})) == ()

    def test_splits_on_commas_and_newlines(self) -> None:
        assert parse_smell_exclusions(
            _settings("tests/reference\n vendor , docs/generated"),
        ) == ("tests/reference", "vendor", "docs/generated")

    def test_anchored_form_is_canonicalised_like_gitignore(self) -> None:
        # A slash-free "/vendor" keeps its anchor; without it pathspec would
        # float the pattern to any depth (see scan_exclusions._explode).
        assert parse_smell_exclusions(_settings("/vendor")) == ("/vendor",)

    def test_negation_is_dropped(self) -> None:
        # Same reason as scan exclusions: no re-include form downstream.
        assert parse_smell_exclusions(
            _settings("vendor, !vendor/keep"),
        ) == ("vendor",)

    def test_malformed_json_is_not_fatal(self) -> None:
        assert parse_smell_exclusions("{not json") == ()

    def test_non_object_settings_are_not_fatal(self) -> None:
        assert parse_smell_exclusions(json.dumps(["vendor"])) == ()

    def test_non_object_section_is_not_fatal(self) -> None:
        assert parse_smell_exclusions(
            json.dumps({SMELL_EXCLUSIONS_SETTINGS_KEY: "vendor"}),
        ) == ()

    def test_non_string_paths_is_not_fatal(self) -> None:
        assert parse_smell_exclusions(_settings(["vendor"])) == ()
        assert parse_smell_exclusions(_settings(None)) == ()

    def test_blank_paths_yields_nothing(self) -> None:
        assert parse_smell_exclusions(_settings("   \n  ")) == ()
