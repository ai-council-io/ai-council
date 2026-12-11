"""Rendering facts about a review finding, shared by its two readers.

**Why this is not in `severity.py`.** It needs the proto stubs, and `severity.py`
is re-exported by `ai_council_plugins.providers.types` — a package that declares
no proto dependency. A lazy import there would still POISON it:
`test_proto_free_bundles_stay_proto_free` measures REACHABILITY, not import-time
cost, and it is right to — a deferred `ImportError` in a proto-free bundle is a
production crash on whichever path calls the function, which is worse than a
container that refuses to start.

So the proto-aware half lives here, where only proto-carrying callers reach it
(the api-gateway route and the MCP review tool), and the scale itself stays lean.
"""

from __future__ import annotations

from ai_council_proto.ai_council.review.v1 import Severity as ProtoSeverity

from ai_council_shared.severity import Severity


def severity_name(value: object) -> str:
    """A proto severity as a grade in the PRODUCT's vocabulary, or ``""``.

    **What this does NOT do:** it does not grade. ``UNSPECIFIED`` becomes the
    empty string — UNGRADED, which is not ``info``. Absence and the lowest grade
    are different facts and only the second is a judgement, so a caller that
    substitutes a default here re-creates the inversion the shared scale exists
    against.

    One implementation because there are two readers: the api-gateway renders
    this field for a PERSON and the MCP review tool for an AGENT. Two
    implementations would let the two surfaces disagree about the same finding.

    Derived by NAME off the shared scale rather than through a table beside it: a
    table would be the hand-maintained registry a new member could silently miss.

    ``==`` on the value, never ``is`` on the member: betterproto leaves an
    ASSIGNED enum field as a raw ``int`` and a DEFAULTED one as the Enum member,
    so identity comparison is true exactly where nobody set the field (AF-228).
    """
    for member in Severity:
        if ProtoSeverity[member.name].value == int(value):  # type: ignore[call-overload]
            return str(member.value)
    # Reached by `UNSPECIFIED` and by nothing else: the shared scale has no
    # member for it, which is the point — ungraded is not a grade. Falling
    # through rather than special-casing keeps the two facts one branch apart.
    return ""
