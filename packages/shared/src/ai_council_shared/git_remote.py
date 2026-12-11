"""What a git remote names, reduced to what every spelling of one repository shares.

Git prints one repository's address in several shapes — ``https://host/path``,
``ssh://user@host[:port]/path``, the scp-like ``[user@]host:path`` that SSH clones default
to — each with or without a trailing ``.git`` or ``/``, and sometimes with credentials in
the URL. A developer's checkout routinely carries a different shape from the one Council
recorded for the same repository, so comparing the strings answers "no such repository" on
the most ordinary input there is.

## What this does NOT do

It never says two addresses are the same repository because both could not be read. An
unparseable remote, an empty one and a filesystem path all reduce to ``("", "")``, and
:func:`same_remote` refuses to match that — otherwise the first repository of any project
would be chosen for every caller whose remote is odd, which is a confident wrong answer
rather than a refusal. A LOCAL repository therefore never matches by remote: its address
is a path on Council's disk, and nothing a developer's checkout prints can name it.

It does not resolve anything over the network — no redirects, no renamed projects, no
mirrors. Two remotes that are the same repository only because a forge redirects one to
the other are two different answers here.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

#: scp-like SSH remote: ``[user@]host:path`` (no scheme). ``host`` excludes ``/`` and ``:``
#: so the FIRST ``:`` delimits host from path. Applied only when the URL has no ``://``.
_SCP_LIKE_SSH = re.compile(r"^(?:[^@/]+@)?(?P<host>[^/:]+):(?P<path>.+)$")


def remote_identity(url: str) -> tuple[str, str]:
    """Reduce a git remote to ``(host, path)``: host lower-cased, ``.git`` and slashes gone.

    ``urlparse`` cannot read the scp-like form (it yields no hostname), and that is the
    default remote of every SSH clone, so it is split by hand — missing it once sent every
    SSH-cloned local project down the bundle path instead of matching its forge. Anything
    that is neither form reduces to ``("", "")``.
    """
    url = url.strip()
    if "://" not in url:
        match = _SCP_LIKE_SSH.match(url)
        if not match:
            return "", ""
        host, path = match.group("host"), match.group("path")
    else:
        parsed = urlparse(url)
        host = parsed.hostname or ""
        path = parsed.path or ""
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[: -len(".git")]
    path = path.strip("/")
    if not host or not path:
        return "", ""
    return host.lower(), path


def same_remote(left: str, right: str) -> bool:
    """Whether two remotes name one forge repository.

    The PATH is compared case-insensitively because the forges this product talks to
    route it that way: a checkout cloned as ``Team/Repo`` reaches the project Council
    recorded as ``team/repo``. Two unreadable remotes are never the same repository.
    """
    a = remote_identity(left)
    b = remote_identity(right)
    if not a[0] or not b[0]:
        return False
    return a[0] == b[0] and a[1].lower() == b[1].lower()


__all__ = ["remote_identity", "same_remote"]
