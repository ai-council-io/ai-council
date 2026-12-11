"""`index.html` must revalidate, or a rebuild never reaches a returning browser.

## What this file does NOT do

It reads `ui/nginx-server-common.conf` in this checkout, so it says nothing about
what a deployed proxy actually sends — an image built before an edit here keeps
serving the old headers and this gate stays green. That blind spot is shared with
`test_the_proxy_holds_the_review_it_advertises.py` and named there too. It also
cannot say whether a browser obeys the directive; what it judges is that the
directive is stated at all, because the failure below came from stating nothing.

## The defect, measured live on 2026-09-10

`ui` was rebuilt and recreated; `docker exec` confirmed the container served
`assets/index-DB-C8R00.js` and that the previous chunk `ReviewPage-CC1gA83K.js`
was **gone from the image** (`ls … | grep -c` → 0). A browser tab that had loaded
the app minutes earlier then re-navigated to the same route and loaded
`index-BxFufVho.js` + `ReviewPage-CC1gA83K.js` — the OLD index, naming a chunk the
server no longer has. Nothing failed loudly: React ran the previous build.

The cause is an omission, not a wrong value. Hashed assets carry
`expires 1y; Cache-Control: public, immutable`, which is right — their names change
with their content. `index.html` is served by the SPA fallback with no cache
directive at all, so the browser falls back to HEURISTIC freshness (a fraction of
the age implied by `Last-Modified`) and may reuse it for minutes or hours. Measured
headers for `/index.html` at the time: `Last-Modified` and `ETag`, no
`Cache-Control`.

So the entry document — the one file whose name never changes and whose whole job
is to name today's chunk hashes — was the one file allowed to go stale.

## Why a gate rather than a comment at the location

The two halves must stay opposite: the document that names the hashes revalidates,
the hashed files never do. Written as prose, the next person adding a location has
no way to notice that the pair is a pair. Written as a test, an `immutable` that
creeps onto the fallback, or a `no-cache` that creeps onto the assets, fails here.

## The same defect from the other side, measured 2026-10-23

"Hashed" was decided by EXTENSION (`location ~* \\.(js|css|…|svg)$`), not by where
Vite puts hashed files. `ui/public/favicon.svg` — a name that never changes — then
answered `Cache-Control: public, immutable` with a year's `Expires`, so a redrawn icon
would not reach a returning browser. Only Vite's `assets/` directory holds names that
change with their content; `immutable` belongs to that directory and nowhere else.
"""
from __future__ import annotations

import re
from pathlib import Path

UI = Path(__file__).resolve().parents[3] / "ui"
CONF = UI / "nginx-server-common.conf"
HASHED_DIRECTORY = "assets"
_LOCATION = re.compile(r"^\s*location\s+(?P<spec>[^{]*?)\s*(?=\{)", re.MULTILINE)


def _block(pattern: str) -> str:
    """The body of the first location whose header matches *pattern*."""
    text = CONF.read_text(encoding="utf-8")
    start = re.search(pattern, text)
    assert start, f"no location matching {pattern!r} in {CONF} — the gate lost its subject"
    # Find the location's OWN opening brace rather than assuming the header
    # pattern consumed it. Both mistakes here are silent and were both made:
    # starting at depth 0 returns an EMPTY body (every `in` assertion then fails
    # for a reason unrelated to the subject), and starting mid-header — which is
    # what happens when the pattern stops before the brace — swallows the header
    # remainder and then runs past the closing brace into whatever follows. The
    # second is the dangerous one: it only looked right because this location
    # happens to be LAST in the file, so a block added after it would have been
    # read as part of this one.
    # The pattern must not CONSUME the opening brace — `_block` finds it here.
    # A pattern ending in `\{` makes `find("{", start.end())` land on the NEXT
    # location's brace, and the returned body is then a DIFFERENT block that
    # still looks plausible. Both callers below were reading the assets block
    # until this was caught: two different patterns returned identical bodies,
    # which is the observation that gave it away.
    assert not text[start.start():start.end()].rstrip().endswith("{"), (
        f"pattern {pattern!r} consumes the opening brace — use a lookahead"
    )
    brace = text.find("{", start.end())
    assert brace != -1, f"no opening brace after {pattern!r}"
    depth, out, i = 1, [], brace + 1
    while i < len(text) and depth > 0:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        out.append(ch)
        i += 1
    body = "".join(out)
    assert body.strip(), f"extracted an empty body for {pattern!r} — the reader is broken, not the conf"
    return body


def test_the_spa_entry_document_is_revalidated() -> None:
    """The half that was missing, and the reason a deploy could not land."""
    fallback = _block(r"location\s+/\s*(?=\{)")

    assert "no-cache" in fallback or "no-store" in fallback, (
        "the SPA fallback serves index.html with no cache directive, so a browser "
        "applies heuristic freshness to the one document that names the current "
        "chunk hashes — a rebuild then does not reach a returning tab. Measured "
        f"2026-09-10. Block was: {fallback.strip()!r}"
    )


def _locations() -> dict[str, str]:
    """Every location in the conf, its match spec mapped to its body."""
    text = CONF.read_text(encoding="utf-8")
    return {
        m["spec"]: _block(re.escape(m.group(0).strip()) + r"\s*(?=\{)")
        for m in _LOCATION.finditer(text)
    }


def test_the_location_reader_sees_the_real_conf() -> None:
    """Control: the reader below finds the fallback and the proxies, not an empty set."""
    specs = _locations()
    assert "/" in specs
    assert len(specs) > 5, f"read only {sorted(specs)} — the reader lost its subject"


def test_only_the_hashed_directory_is_immutable() -> None:
    """`immutable` is right only where a name changes with its content."""
    immutable = sorted(spec for spec, body in _locations().items() if "immutable" in body)

    assert immutable == [f"^~ /{HASHED_DIRECTORY}/"], (
        "a location that is not Vite's hashed directory serves files `immutable`; a "
        "file there whose name never changes (ui/public/*, e.g. favicon.svg) then never "
        f"reaches a returning browser. Locations carrying immutable: {immutable}"
    )


def test_no_stable_name_is_served_from_the_hashed_directory() -> None:
    """The directory is only as hashed as Vite keeps it: its own output, nothing copied in."""
    public = UI / "public"
    copied_in = [
        str(path.relative_to(public))
        for path in public.rglob("*")
        if path.is_file() and path.relative_to(public).parts[0] == HASHED_DIRECTORY
    ]
    assert copied_in == [], f"ui/public files land in the immutable directory: {copied_in}"
    assert "assetsDir" not in (UI / "vite.config.ts").read_text(encoding="utf-8"), (
        f"vite.config.ts moves Vite's hashed output; the immutable location names /{HASHED_DIRECTORY}/"
    )


def test_hashed_assets_stay_immutable() -> None:
    """The opposite half, and the control: if this ever reads `no-cache` the two
    directives have been confused for each other and every asset is re-fetched."""
    assets = _block(rf"location\s+\^~\s+/{HASHED_DIRECTORY}/\s*(?=\{{)")

    assert "immutable" in assets, (
        "hashed assets must stay immutable — their names change with their "
        f"content, so revalidating them buys nothing. Block was: {assets.strip()!r}"
    )
    assert "no-cache" not in assets, (
        "an entry-document directive has been copied onto the hashed assets; they "
        "are opposites, not variants"
    )
