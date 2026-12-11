"""What an external analysis source's pre-flight probe answers, and what a repair achieved.

These are the types a build's source probe speaks in. The probe itself belongs to the source
(a build's extension supplies it); the open analysis-worker reads its answer — the connection
test, the pull's pre-flight, the health loop and the repair route all render these values
without knowing which engine produced them.
"""

from __future__ import annotations

from pydantic import BaseModel


class Remedy(BaseModel):
    """A repair for one status that AI Council can run itself.

    A status that names a remedy is one the product can fix on request. ``label`` is the button
    text — the SAME string the probe's message tells the reader to press, so the instruction and
    the action cannot disagree. ``irreversible`` says the caller must confirm before running it.
    """

    id: str
    label: str
    description: str
    irreversible: bool = False


class ServerStatus(BaseModel):
    """Outcome of a source's pre-flight probe.

    ``message`` is empty exactly when the server is operational; otherwise it is a
    self-contained operator-readable sentence: what is wrong and what to do.

    ``remedy`` is set when that "what to do" is something AI Council can do itself — the caller
    may offer it as an action instead of reprinting the instruction.
    """

    status: str
    operational: bool
    version: str = ""
    message: str = ""
    remedy: Remedy | None = None


class RemedyResult(BaseModel):
    """What running a :class:`Remedy` achieved. Never an exception.

    ``applied`` means the server took the work on — NOT that the server is well again: a
    migration answers the moment it starts. The truth about the server afterwards comes from a
    fresh probe, never from here. ``detail`` is the server's own account, rendered verbatim to
    the operator.
    """

    remedy_id: str
    applied: bool
    detail: str
