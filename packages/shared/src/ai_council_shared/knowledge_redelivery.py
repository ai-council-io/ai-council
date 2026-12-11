"""What a reader holds of the knowledge base, and for how long it counts (ADR-157, KC-0.1).

graph-service withholds an entry the reader already holds and sends its address instead
(`graph_service.domain.redelivery`). What the reader holds is said by the hook that showed it:
the request's `held` lists the entries shown WHOLE in the reader's current window of context,
each keyed by `delivery_key` and aged in minutes. The window is the installation's setting unless
the reader names their own in their context-delivery settings (ADR-149).

## What it does not do

It does not know whether the reader still remembers an entry inside its window: a context that
was never compacted is taken to hold everything shown in it. Its bound is the person's window —
past it an entry arrives whole again, whatever the hook recorded.
"""

from __future__ import annotations

import hashlib

#: The longest window anyone may set, in minutes (one day). Shared by graph-service's own setting,
#: the per-request field it serves and the gateway that stores a person's choice, so the three
#: cannot disagree about it. The hook reads no entry older than this into `held`.
REDELIVERY_WINDOW_MAX_MINUTES = 1_440

#: The most entries a request may say the reader holds. The list rides the REQUEST LINE of
#: `context-for-path` — about 22 characters an entry, so 256 of them are 5.6 KB — and every
#: proxy on the road must take a longer line than that: nginx's `large_client_header_buffers`
#: in `ui/nginx-server-common.conf` sits above it and names this constant. Past the cap an entry
#: is not held, so it arrives again: the repeat direction, never the loss.
HELD_MAX_ITEMS = 256


def delivery_key(fqn: str, content_hash: str) -> str:
    """The identity of one entry AS SHOWN: its full fqn and the version of its body.

    blake2b with an 8-byte digest over ``fqn + "\\n" + content_hash`` — sixteen lowercase hex
    characters. The version is part of the key on purpose: a reader shown an entry holds THAT
    text, and an entry corrected since then must reach it again rather than be withheld under
    "you already have this". An entry written before ADR-053 has no `content_hash`; both ends
    key it over the empty string, so it still matches.

    The hooks compute the same key without this package (the hook program's `delivery_key.rs`,
    which `council-hooks knowledge-read` runs), so this is a wire contract, not an implementation detail: installed
    hooks update only at their next session start, and never where self-update is off, so a
    change here that they do not share leaves every reader holding nothing the server can match.
    `tests/unit/test_hooks/test_the_hook_keys_what_it_showed_as_the_server_does.py` holds the
    copies together; the value itself is pinned in graph-service's tests.
    """
    return hashlib.blake2b(f"{fqn}\n{content_hash}".encode(), digest_size=8).hexdigest()
