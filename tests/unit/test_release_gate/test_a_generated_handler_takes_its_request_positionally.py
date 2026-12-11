"""A regeneration that skips the positional-only pass must fail HERE, not in review.

`scripts/gen-proto.sh` runs `_positional_only_handlers.py` over the generated tree so that a
servicer may call its argument `request` while betterproto names the base's parameter after the
request MESSAGE (`project_request`). Without that pass pyright reports every servicer method as
a narrowed override — 66 of them on 2026-09-11, dense enough to bury a real one, which it did.

The pass is a post-gen step, so the failure mode it guards is silent by construction: someone
regenerates, the stubs come back with named parameters, nothing errors, and the warnings simply
return. Two assertions, because either alone is green on a broken tree:

* **the tree is patched** — every handler takes its request positionally. Derived by WALKING the
  generated package, never from a list of service names: such a list goes stale on the day a
  service is added, and it goes stale silently, since the missing class just keeps its warnings.
* **the script still calls the pass** — a tree patched by hand today says nothing about the next
  `gen-proto.sh` run, and the tree is committed, so it can stay right while the pipeline that
  produces it has stopped doing this.

Mutations, each seen red before this file was trusted:
  1. strip `, /` from one handler          -> the walk names that handler
  2. remove the call from `gen-proto.sh`   -> the pipeline assertion fires
  3. point the walk at an empty directory  -> the population floor fires
"""

from __future__ import annotations

import ast
import pathlib

import pytest

_REPO = pathlib.Path(__file__).resolve().parents[3]
_STUBS = _REPO / "packages/proto-gen/src/ai_council_proto/ai_council"
_GEN_PROTO = _REPO / "scripts/gen-proto.sh"

#: The dispatcher's own parameter. `__rpc_*` methods are betterproto's plumbing and nothing
#: overrides them, so there is no override to make compatible — see the pass's docstring.
_DISPATCHER_PARAM = "stream"

#: A floor, not the expectation. The expectation is "every handler", which is what actually
#: discriminates; this only refuses a walk that found nothing — a green produced by an empty
#: population is indistinguishable from a green produced by a correct one. Set well under the
#: 405 handlers measured on 2026-09-11 so that deleting a service is not a test failure.
_MIN_HANDLERS = 200


def _handlers() -> tuple[list[str], list[str]]:
    """Every generated handler, split by whether its request is still addressable BY NAME.

    One walk for both halves, deliberately: two walks answering one question drift, and the
    drift is invisible because each looks right on its own — the population floor and the
    property would then be measured over different sets.
    """
    named: list[str] = []
    positional: list[str] = []
    for path in sorted(_STUBS.rglob("*.py")):
        source = path.read_text()
        if "ServiceBase" not in source:
            continue
        for cls in ast.parse(source).body:
            if not isinstance(cls, ast.ClassDef):
                continue
            if not any(isinstance(b, ast.Name) and b.id == "ServiceBase" for b in cls.bases):
                continue
            for fn in cls.body:
                if not isinstance(fn, ast.AsyncFunctionDef):
                    continue
                spec = fn.args
                where = f"{path.relative_to(_REPO)}::{cls.name}.{fn.name}"
                # `self` plus exactly one more, on whichever side of the `/` it sits.
                by_name = spec.args[1:] if spec.args[:1] and spec.args[0].arg == "self" else []
                by_position = (
                    spec.posonlyargs[1:]
                    if spec.posonlyargs[:1] and spec.posonlyargs[0].arg == "self"
                    else []
                )
                if len(by_name) == 1 and by_name[0].arg != _DISPATCHER_PARAM:
                    named.append(where)
                elif len(by_position) == 1 and by_position[0].arg != _DISPATCHER_PARAM:
                    positional.append(where)
    return named, positional


def test_the_walk_found_a_population_to_judge() -> None:
    named, positional = _handlers()
    found = len(named) + len(positional)
    assert found >= _MIN_HANDLERS, (
        f"only {found} generated handlers found under {_STUBS} — a gate that judges nothing "
        f"reports green for the same reason a correct one does"
    )


def test_every_generated_handler_takes_its_request_positionally() -> None:
    offenders, _positional = _handlers()
    assert not offenders, (
        "these generated handlers still name their request parameter, so every servicer "
        "overriding them reads as a narrowed override:\n  "
        + "\n  ".join(offenders[:20])
        + (f"\n  ... and {len(offenders) - 20} more" if len(offenders) > 20 else "")
        + "\nRe-run `bash scripts/gen-proto.sh`, or the pass alone:\n"
        "  python3 scripts/_positional_only_handlers.py "
        "packages/proto-gen/src/ai_council_proto/ai_council"
    )


def test_gen_proto_still_runs_the_pass() -> None:
    """A patched tree today says nothing about the next generation."""
    if not _GEN_PROTO.exists():  # pragma: no cover - the script is committed
        pytest.skip(f"{_GEN_PROTO} not present")
    # COMMENTS STRIPPED FIRST, and that is the whole assertion. Searching the raw text was
    # green against the mutation that disables the call, because commenting a line out leaves
    # its text in the file. Measured 2026-09-11: the comment block in `gen-proto.sh` does NOT
    # name the script today, so the raw search would still catch a DELETION — it is the
    # comment-out it cannot see, and one sentence added to that block would close the last
    # door too. Second instance of this shape in one session: an assertion that a nearby
    # comment can satisfy cannot answer wrongly.
    executable = "\n".join(
        line for line in _GEN_PROTO.read_text().splitlines() if not line.lstrip().startswith("#")
    )
    assert "_positional_only_handlers.py" in executable, (
        "scripts/gen-proto.sh no longer RUNS the positional-only pass (the name may still "
        "appear in a comment). The committed stubs can stay correct while the pipeline that "
        "regenerates them has stopped patching, so the next regeneration would silently "
        "restore 66 override warnings."
    )
