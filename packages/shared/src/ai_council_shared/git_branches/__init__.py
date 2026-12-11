"""Read-only git plumbing over Council's clones (ADR-061 §7, B1.2.a).

Nothing here mutates a repository — the clone this runs against is also what analysis
reads, and a stray checkout would race it.

The package holds no code of its own: import from the module that defines a name.
``runner`` is the only module that starts git.
"""
