"""The TOML pieces a task's Codex ``config.toml`` is rendered from read back, with ``tomllib`` — the
reader Codex's format follows — as what they render; never with this module's own code.

Putting Council's table into a config a person keeps is the hook program's
(``council-hooks/src/install/toml_table.rs``) and is tested there.
"""

from __future__ import annotations

import tomllib

from claude_bridge import codex_toml


def test_a_string_is_escaped_as_a_basic_string() -> None:
    value = 'a"b\\c\nd\x01\x7fé'
    assert tomllib.loads(f"v = {codex_toml.basic_string(value)}")["v"] == value


def test_a_string_array_reads_back_as_its_list() -> None:
    values = ["--stdio", 'q"', "Иван"]
    assert tomllib.loads(f"a = {codex_toml.string_array(values)}")["a"] == values


def test_a_key_that_is_not_bare_is_quoted_and_a_header_reads_back_as_its_path() -> None:
    assert codex_toml.key("ai-council") == "ai-council"
    assert codex_toml.key("ai.council") == '"ai.council"'
    text = codex_toml.header(("mcp_servers", "ai.council", "env")) + '\nK = "v"\n'
    assert tomllib.loads(text) == {"mcp_servers": {"ai.council": {"env": {"K": "v"}}}}
