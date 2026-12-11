"""The tests' reader of JSON with comments (``jsonc_reader``) answers what is known before the run: a
comment or a trailing comma outside a string goes, the same characters inside a string stay, plain JSON
reads as ``json.loads`` reads it, and a text that is not JSON once they go is refused."""
from __future__ import annotations

import json

import pytest

from tests.unit.test_hooks import jsonc_reader


@pytest.mark.parametrize(("text", "value"), [
    ('{\n  // mine\n  "a": 1, /* b */ "b": [1, 2,],\n}\n', {"a": 1, "b": [1, 2]}),
    ('{"a": "x // not a comment", "b": "/* nor this */"}', {"a": "x // not a comment", "b": "/* nor this */"}),
    ('{"a": "a \\" quote, ]", "b": {"c": null,},}', {"a": 'a " quote, ]', "b": {"c": None}}),
    ('{"a": "ends in a backslash \\\\", // then a comment\n "b": 2}', {"a": "ends in a backslash \\", "b": 2}),
])
def test_comments_and_trailing_commas_outside_strings_go(text: str, value: dict) -> None:
    assert jsonc_reader.loads(text) == value


def test_plain_json_reads_as_json_reads_it() -> None:
    text = json.dumps({"mcpServers": {"x": {"args": ["a,", "]"], "env": {}}}}, indent=2)
    assert jsonc_reader.loads(text) == json.loads(text)


def test_zed_s_own_settings_read_as_an_object() -> None:
    assert jsonc_reader.loads(jsonc_reader.ZED), "Zed's own file holds settings"


@pytest.mark.parametrize("text", ['{ not json', '{"a": 1 /* open', '{"a": [}', '[1, 2]'])
def test_a_text_that_is_not_json_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        jsonc_reader.loads(text)
