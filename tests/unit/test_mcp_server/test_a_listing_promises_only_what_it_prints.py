"""The listing's docstring promises what the listing PRINTS, measured on the renderer.

`list_knowledge` said "each rendered as an excerpt rather than a body", and `get_knowledge`
named it beside `explore_entity` and `brief_me_on` as a place an excerpt comes from. It
renders no body text at all — type, format, linked, title, fqn, branches, tags and nothing
else — so both sentences sent a reader looking for an opening paragraph that was never there.

Which way to fix it is a real choice and it was made deliberately: the listing stays
name-only. `explore_entity` (300 characters, `formatters.format_entity`) and `brief_me_on`
already quote bodies for a handful of entries about ONE subject; `list_knowledge` answers with
fifty entries at its default limit, and the delivery work this sits inside exists because that
channel is already the expensive one. Fifty openings is not a middle tier, it is the same
flood through a different door.

## What these two tests cannot do

Test B forbids the WORD. A promise phrased around it — "returns the opening of each entry",
"shows the first lines" — is not caught, and no gate here parses prose well enough to catch
it. What is caught is the whole class of "somebody taught the renderer to excerpt (or stopped
it) and did not revisit the docstring", because test A measures the renderer rather than
restating it.

WHAT TURNS THESE RED, run 2026-09-09 before they were trusted:

  add `lines.append(f"    <excerpt>{xml_text(str(e.get('content',''))[:300])}</excerpt>")`
  beside the `<title>` line in `_format_knowledge_list`
      -> test_the_listing_prints_no_body_text          FAILED (marker rendered)
  put the word back in either docstring
      -> test_neither_docstring_promises_an_excerpt    FAILED (that is the state this fixes)
"""
from __future__ import annotations

from typing import Any

from mcp_server.tools.formatters import format_entity
from mcp_server.tools.knowledge_tool import (
    _format_knowledge_list,
    get_knowledge,
    list_knowledge,
)

#: Alphanumeric so no XML escaping can hide it, and unique so it cannot arrive from anywhere
#: but the body we put it in.
MARKER = "BODYTEXTMARKER7f3a9"

_ENTRY: dict[str, Any] = {
    "fqn": "p::knowledge/note/a",
    "type": "note",
    "format": "markdown",
    "title": "An entry whose body is long enough to excerpt",
    "content": f"{MARKER} and then several hundred more characters of body. " + "x" * 800,
    "tags": ["t"],
}


def test_the_listing_prints_no_body_text() -> None:
    """The measurement the docstrings are judged against.

    Not "the renderer has no excerpt branch" — that is read off the code by the same person
    who would forget it. The body goes IN and is looked for on the way out.
    """
    out = _format_knowledge_list(
        {"entries": [_ENTRY], "total": 1, "offset": 0, "limit": 50, "by_type": {"note": 1}},
    )

    assert _ENTRY["title"] in out, "the fixture never reached the renderer"
    assert MARKER not in out, (
        "the listing now prints body text — that is a fine thing to do, but both docstrings "
        "below say it does not, and get_knowledge's list of excerpting surfaces omits it"
    )


def test_the_probe_can_see_an_excerpt_where_one_exists() -> None:
    """Positive control, with the answer known before the run.

    `format_entity` — the renderer behind `explore_entity` — excerpts a knowledge body at 300
    characters. Without this row, a fixture that silently failed to reach ANY renderer would
    make the test above green for the wrong reason, which is the failure that gate exists to
    avoid in the first place.
    """
    out = format_entity({"fqn": "file/x", "name": "x", "knowledge": [_ENTRY]})

    assert MARKER in out, "the probe cannot detect an excerpt, so its absence proves nothing"


def test_neither_docstring_promises_an_excerpt() -> None:
    """The word is the promise. Both sentences that carried it are named in the module
    docstring; this asserts the state, not the wording that reached it."""
    listing_doc = list_knowledge.__doc__ or ""
    reader_doc = get_knowledge.__doc__ or ""

    # Control: prove we are reading the TOOLS' docstrings and not a decorator's. `@mcp.tool()`
    # returns a wrapper, and a wrapper's own `__doc__` would make every assertion below pass
    # while measuring nothing.
    assert "AND-combined" in listing_doc, "this is not list_knowledge's docstring"
    assert "read the FULL text" in reader_doc, "this is not get_knowledge's docstring"

    assert "excerpt" not in listing_doc.lower(), (
        "list_knowledge's docstring promises an excerpt its renderer does not print"
    )
    assert "list_knowledge" not in _excerpt_sources(reader_doc), (
        "get_knowledge names list_knowledge as a source of excerpts; it renders none"
    )


def _excerpt_sources(doc: str) -> str:
    """The one sentence of `get_knowledge` that enumerates where an excerpt comes from.

    Scoped to that sentence on purpose: the docstring may legitimately say the word elsewhere
    (it is the whole reason the tool exists), and a whole-docstring ban would forbid it saying
    so at all.
    """
    _, _, after = doc.partition("excerpt")
    return after.split(".")[0]
