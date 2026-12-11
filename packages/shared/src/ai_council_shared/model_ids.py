"""A model id as a CLI may spell it, and as an endpoint answers it.

Claude Code lets a model name carry a trailing ``[...]`` CONTEXT-WINDOW qualifier
(``deepseek-flash[1m]``). The qualifier is a request parameter, not part of the id the
model endpoint knows: the CLI sends the base id and ``message.model`` comes back
without the suffix. Any code that compares "the model we asked for" with "the model
that answered" must therefore compare the BASE ids, or it reads one model as two —
a clean answer becomes "answered by someone else", and a same-model second opinion
becomes "another family".

This is the one place that rule is written; the review recorder and the knowledge
review's family check both read it from here.
"""

from __future__ import annotations


def model_without_context_qualifier(model: str) -> str:
    """``model`` without a trailing ``[...]`` qualifier; otherwise itself.

    Only a suffix that closes at the very end is removed, and only when a non-empty
    base precedes it: ``[1m]`` alone is not a base, and ``a[b]c`` is a bracket inside
    the name, not a qualifier.
    """
    name = model.strip()
    if name.endswith("]"):
        opening = name.rfind("[")
        if opening > 0:
            return name[:opening].strip()
    return name


__all__ = ["model_without_context_qualifier"]
