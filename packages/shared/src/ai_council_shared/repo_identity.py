"""Whether a checkout's remote and a project's `canonical_url` name the same repository.

The server's half of the identity the hook program computes on a developer's machine
(`council-hooks/src/git.rs`), which carries its own copy of the formula;
`tests/unit/test_shared/test_a_repository_has_one_identity_on_both_sides.py` holds the two equal.

An identity is the lower-cased `host/path`, without the scheme, the user, the port or `.git`. A
repository on a filesystem path is known by that path, `path:/srv/git/repo`. What names no repository
has the empty identity, and an empty identity equals nothing.

The bridge sends only `identity_digest` of a remote: a foreign repository's location is none of the
server's business, and what is compared here needs no address to leave the machine.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlsplit

__all__ = ["identity_digest", "repository_identity"]


def _on_a_host(host: str, path: str) -> str:
    path = path.strip("/").removesuffix(".git").rstrip("/")
    return f"{host}/{path}".lower() if host and path else ""


def _on_a_path(path: str) -> str:
    path = path.rstrip("/").removesuffix(".git").rstrip("/")
    return f"path:{path}" if path else ""


def repository_identity(address: str) -> str:
    """The identity of one address, or "" when it names no repository."""
    address = address.strip()
    if "://" in address:
        try:
            parts = urlsplit(address)
            host = parts.hostname or ""
        except ValueError:
            return ""
        return _on_a_path(parts.path) if parts.scheme == "file" else _on_a_host(host, parts.path)
    if address.startswith("/"):
        return _on_a_path(address)
    # What is left with a colon before any slash is git's scp form: [user@]host:path.
    before, colon, path = address.partition(":")
    if colon and "/" not in before:
        return _on_a_host(before.rpartition("@")[2], path)
    return ""


def identity_digest(identity: str) -> str:
    """What is compared on the wire: sha256 of the identity, first 16 hex digits; "" for none."""
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16] if identity else ""
