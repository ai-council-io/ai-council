#!/usr/bin/env bash
# Generate the betterproto stubs of a tree of protos:
#
#   bash scripts/gen-proto.sh [PROTO_DIR]      # PROTO_DIR defaults to this repository's proto/
#
# PROTO_DIR holds ai_council/<package>/<version>/*.proto with its buf.yaml and buf.gen.yaml. The
# stubs go where that buf.gen.yaml's `out:` says (relative to PROTO_DIR), a module directory
# <package root>/src/<module>; the staging tree and the lock sit in <package root>.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
PROTO_DIR="$(cd "${1:-$ROOT_DIR/proto}" && pwd)"

if [ ! -f "$PROTO_DIR/buf.gen.yaml" ]; then
  echo "ERROR: no buf.gen.yaml in $PROTO_DIR — nothing says where its stubs go" >&2
  exit 1
fi
out_rel="$(sed -n '/^[[:space:]]*out:/{s/^[[:space:]]*out:[[:space:]]*//;s/[[:space:]]*$//;p;q;}' "$PROTO_DIR/buf.gen.yaml")"
if [ -z "$out_rel" ]; then
  echo "ERROR: $PROTO_DIR/buf.gen.yaml names no out: — there is nowhere to put the stubs" >&2
  exit 1
fi
OUT_DIR="$(realpath -m "$PROTO_DIR/$out_rel")"
PACKAGE_ROOT="$(dirname "$(dirname "$OUT_DIR")")"
mkdir -p "$PACKAGE_ROOT"

# The betterproto plugin lives in the project venv.
export PATH="$ROOT_DIR/.venv/bin:$PATH"

echo "Generating protobuf stubs with buf..."
cd "$PROTO_DIR"

buf lint

# Pre-flight: detect cached bytecode that the current user can't delete.
# Root-owned ``__pycache__`` artefacts under the proto-gen tree are a
# recurring trap — historically they came from containers that
# bind-mounted ``packages/proto-gen/`` (since fixed: ``PYTHONDONTWRITEBYTECODE=1``
# is set in every service Dockerfile, so freshly-built images stop
# producing them).  Anything left from before that fix still blocks
# ``rm -rf`` here, and the resulting error was confusing.  Print a
# clear instruction instead of letting ``set -e`` kill the script
# mid-sentence.
if find "$OUT_DIR/ai_council" -type d -name '__pycache__' -not -user "$(id -u)" -print -quit 2>/dev/null | grep -q .; then
  cat <<EOF >&2
ERROR: root-owned __pycache__ directories detected under $OUT_DIR/ai_council
These are leftovers from older container runs that bind-mounted the
proto-gen source tree.  Current Dockerfiles set PYTHONDONTWRITEBYTECODE=1
so this will not recur, but the existing artefacts still block proto
regeneration.  Clean them up once with:

  sudo find $OUT_DIR/ai_council -type d -name __pycache__ -exec rm -rf {} +

then re-run this script.
EOF
  exit 1
fi

# --- Generate beside the live tree, then swap (audit AF-154 / AF-171 / AF-244) ---
#
# This used to be ``rm -rf "$OUT_DIR/ai_council"`` followed by ``buf generate``.
# For the whole of the generation the package did not exist, so anything importing
# it in that window died with ``ModuleNotFoundError`` — three aborted test runs in
# one session on 2026-08-19. Worse, on 2026-08-20 a run left the directory DELETED
# while printing "Proto stubs generated" and returning 0: a silent failure that
# also cost a neighbouring session its unsaved work.
#
# So: build into a staging tree, refuse to swap anything that does not look like a
# complete generation, and replace the live directory with two renames. The window
# in which the package is absent goes from the length of a generation to the gap
# between two renames.
#
# The staging root sits inside the package root (``packages/proto-gen`` for the default
# tree) — the same filesystem, so the renames are atomic — but OUTSIDE ``src/``, so a
# half-written tree is never on anyone's import path.
STAGE="$PACKAGE_ROOT/.gen-stage.$$"
STALE="$PACKAGE_ROOT/.gen-stale.$$"
cleanup_stage() { rm -rf "$STAGE" "$STALE" 2>/dev/null || true; }
trap cleanup_stage EXIT

# One generator at a time. Two of them interleaving is how a tree ends up holding
# half of each; the wait is ANNOUNCED because a script that blocks silently is
# indistinguishable from one that hung.
LOCK="$PACKAGE_ROOT/.gen-proto.lock"
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "Another gen-proto.sh is generating; waiting for it to finish..." >&2
  flock 9
fi

# ``-o`` is PREPENDED to the ``out:`` path in buf.gen.yaml (for the default tree
# ``../packages/proto-gen/src/ai_council_proto``). Pointing it at "$STAGE/proto"
# therefore lands the tree at "$STAGE/proto/<out>".
STAGED_OUT="$(realpath -m "$STAGE/proto/$out_rel")"
mkdir -p "$STAGE/proto"
buf generate -o "$STAGE/proto"

# Refuse to publish a generation that did not happen. The expectation is DERIVED
# from the proto tree — every package directory under ``$PROTO_DIR/ai_council/`` must
# have come out the other side — rather than from a list somebody maintains, which
# is the list that goes stale on the day a package is added.
staged_root="$STAGED_OUT/ai_council"
missing=""
expected=0
for pkg_dir in "$PROTO_DIR"/ai_council/*/; do
  [ -d "$pkg_dir" ] || continue
  pkg="$(basename "$pkg_dir")"
  expected=$((expected + 1))
  [ -d "$staged_root/$pkg" ] || missing="$missing $pkg"
done
if [ "$expected" -eq 0 ]; then
  echo "ERROR: no package directories under $PROTO_DIR/ai_council — nothing to expect," >&2
  echo "       so this check cannot vouch for anything. The live stubs are untouched." >&2
  exit 1
fi
if [ -n "$missing" ]; then
  echo "ERROR: buf generate produced no output for:$missing" >&2
  echo "       ($expected package(s) expected under $staged_root)" >&2
  echo "       The live stubs are UNTOUCHED — nothing was deleted." >&2
  exit 1
fi

# A package directory holding several .proto files gets ONE __init__.py, and betterproto
# emits it once per proto that depends on the package; buf keeps the FIRST occurrence and
# drops the rest ("duplicate generated file name ... drop the second occurrence"). Only the
# occurrence generated FROM the package lists every source — one emitted as a dependency
# lists a subset and silently lacks the others' symbols (common/v1 was committed without
# ErrorCode, knowledge/note/a90bf22054d24bf9802d1f32ac1959c7). Which occurrence wins is not
# ours to decide, so the result is checked: every .proto in a package directory must be
# named in its module's `# sources:` header. The expectation is derived from proto/, like
# the check above; a module with no header at all is refused rather than trusted.
incomplete=""
for proto_dir in "$PROTO_DIR"/ai_council/*/*/; do
  [ -d "$proto_dir" ] || continue
  rel="${proto_dir#"$PROTO_DIR/"}"
  rel="${rel%/}"
  init="$STAGED_OUT/$rel/__init__.py"
  # A package that produced no module at all is the check above's business.
  [ -f "$init" ] || continue
  header="$(grep -m1 '^# sources:' "$init" || true)"
  for proto in "$proto_dir"*.proto; do
    [ -f "$proto" ] || continue
    source_name="$rel/$(basename "$proto")"
    case "$header" in
      *"$source_name"*) ;;
      *) incomplete="$incomplete $source_name" ;;
    esac
  done
done
if [ -n "$incomplete" ]; then
  echo "ERROR: generated modules are missing the symbols of:$incomplete" >&2
  echo "       buf kept a dependency's copy of a package module and dropped the complete one." >&2
  echo "       Re-run this script. The live stubs are UNTOUCHED — nothing was deleted." >&2
  exit 1
fi

# The swap moves only ``ai_council``, and as of 2026-08-26 nothing else is left
# to protect: the hand-written modules that used to live beside the generated
# subtree ($OUT_DIR/tenant_scope.py, $OUT_DIR/hook_events.py) moved to
# packages/shared (AF-87). Their survival here depended on the SCOPE of this one
# line, which is exactly why they no longer live in a generated package. Keep the
# narrow scope anyway — it costs nothing and the next hand-written file that lands
# beside the stubs would depend on it again.
mkdir -p "$OUT_DIR"   # a tree generated for the first time has no module directory yet
if [ -d "$OUT_DIR/ai_council" ]; then
  mv "$OUT_DIR/ai_council" "$STALE"
fi
mv "$staged_root" "$OUT_DIR/ai_council"
# Non-fatal: the new tree is already in place and correct. A root-owned
# __pycache__ left by an old container run can make this fail, and failing here
# would report a successful generation as broken.
rm -rf "$STALE" 2>/dev/null || echo "WARNING: could not remove the previous stubs at $STALE" >&2

# --- Post-gen: strip broken oneof validators -------------------------------
#
# betterproto's ``pydantic_dataclasses`` opt emits this block on every
# message that defines a ``oneof``:
#
#     @model_validator(mode="after")
#     def check_oneof(cls, values):
#         return cls._validate_field_groups(values)
#
# That validator runs as ``mode="after"`` — Pydantic invokes it during
# ``__init__`` for every constructed instance, including the empty
# ``cls()`` call inside ``betterproto.Message.parse()``. When parse
# starts, no fields are populated yet, so ``_validate_field_groups``
# raises ``ValueError: Group <name> has no value; all fields are None``
# and the wire decode fails before any field can be read. proto3 spec
# says oneof MAY be unset — the validator's "must have ≥1 set" rule is
# wrong on its face. We strip the block here so deserialisation works.
# Construction-time mistakes (setting two oneof fields at once) are
# caught by betterproto's own runtime check at serialise time.
python3 "$SCRIPT_DIR/_strip_oneof_validator.py" "$OUT_DIR/ai_council"

# --- Post-gen: handler parameters are positional-only ----------------------
#
# betterproto names a handler's parameter after its REQUEST MESSAGE
# (``project_request`` for ``ProjectRequest``); every servicer in this repo
# calls its own argument ``request``. pyright reads that rename as a narrowed
# override and reported it 66 times — noise dense enough to hide a real one,
# which it did: a genuine ``count``/``tuple.count`` collision sat inside it.
#
# The parameter name was never part of the contract. betterproto's own
# dispatcher calls the handler POSITIONALLY::
#
#     response = await self.upsert_node(request)     # __rpc_upsert_node
#
# so declaring it positional-only states what is already true, and the
# diagnostic keeps its teeth: measured with a control, a base that is
# positional-only still reports an override with the WRONG RETURN TYPE.
#
# Stubs are deliberately untouched — those ARE called by keyword.
python3 "$SCRIPT_DIR/_positional_only_handlers.py" "$OUT_DIR/ai_council"

echo "Proto stubs generated in ${OUT_DIR#"$ROOT_DIR/"}/ai_council/"
