"""The write receipt names where a file of a dead path anchor's name lies (defect eb3d62c3).

graph-service puts the places under `elsewhere` on the anchor's `pattern_bindings` row
(`anchor_whereabouts`, its own test); this is the renderer half: the agent reading
`<dead_anchors>` gets the path it should have written, inside the anchor it belongs to.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from mcp_server.tools.formatters import fmt_dead_anchors

WRONG = "services/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java"
RIGHT = "keycloak/server-spi-private/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java"


def _render(binding: dict[str, object]) -> ET.Element:
    lines = fmt_dead_anchors({"pattern_bindings": [binding]}, linked=0, patterns=[WRONG])
    return ET.fromstring("\n".join(lines))


def test_the_dead_anchor_carries_the_place_of_its_file() -> None:
    root = _render({"pattern": WRONG, "matched": 0, "verdict": "no_match", "elsewhere": [RIGHT]})

    [anchor] = root.iter("anchor")
    assert anchor.get("pattern") == WRONG
    assert [f.text for f in anchor.findall("file")] == [RIGHT]
    assert "no file at this path" in (anchor.get("note") or "")


def test_without_a_place_the_anchor_stays_one_line() -> None:
    """Control: the same verdict with nothing found renders as it always did."""
    lines = fmt_dead_anchors(
        {"pattern_bindings": [{"pattern": WRONG, "matched": 0, "verdict": "no_match"}]},
        linked=0, patterns=[WRONG],
    )

    [anchor_line] = [line for line in lines if "<anchor " in line]
    assert anchor_line.rstrip().endswith("/>")
    assert "<file>" not in "\n".join(lines)
