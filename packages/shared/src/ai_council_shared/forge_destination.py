"""Project a forge base onto its network origin without disclosing the installation path."""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlsplit

import httpx

_HOST = re.compile(r"[a-z0-9._-]+|[0-9a-f:]+")
_UNSAFE = re.compile(r"[\x00-\x20\x7f\\?#]|%(?:2f|5c|2e)|(?:^|/)\.{1,2}(?:/|$)", re.I)


def forge_origin(base: str) -> tuple[str, str]:
    """Return canonical HTTP origin and a path equality key. Never echo rejected input."""
    if not base or _UNSAFE.search(base):
        raise ValueError("Invalid forge base")
    try:
        parts = urlsplit(base)
        url = httpx.URL(base)
        host = url.raw_host.decode("ascii")
        port = parts.port
    except (ValueError, httpx.InvalidURL) as exc:
        raise ValueError("Invalid forge base") from exc
    if url.scheme not in {"http", "https"} or not _HOST.fullmatch(host):
        raise ValueError("Invalid forge origin")
    if "@" in parts.netloc or parts.netloc.endswith(":") or port == 0:
        raise ValueError("Invalid forge authority")
    origin = f"{url.scheme}://{url.netloc.decode('ascii')}"
    return origin, hashlib.sha256(url.raw_path.rstrip(b"/")).hexdigest()
