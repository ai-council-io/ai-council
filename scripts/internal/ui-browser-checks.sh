#!/usr/bin/env bash
{
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mode="${1:?expected ui-browser-quick or ui-browser-full}"
artifact_root="${UI_BROWSER_ARTIFACTS_DIR:-$root/ui/test-results/design-system}"
if [[ -n "${KNOWLEDGE_VISUAL_REFERENCE:-}" ]]; then
    reference="$(realpath -e -- "$KNOWLEDGE_VISUAL_REFERENCE")"
    case "$(realpath -m -- "$artifact_root")/" in
        "$reference/"*)
            printf 'Choose an artifact directory outside the visual reference: %s\n' "$reference" >&2
            exit 1
            ;;
    esac
    export KNOWLEDGE_VISUAL_REFERENCE="$reference"
fi
mkdir -p "$artifact_root"
out="$(mktemp -d "$(cd "$artifact_root" && pwd)/$mode.XXXXXXXX")"
printf 'UI browser artifacts: %s\n' "$out"

export KNOWLEDGE_VISUAL_URL="${UI_BROWSER_BASE_URL:-http://localhost}"
export KNOWLEDGE_GEOMETRY_URL="$KNOWLEDGE_VISUAL_URL"
export PLAYWRIGHT_HTML_OPEN=never

cd "$root/ui"
if [[ ! -x ./node_modules/.bin/playwright ]]; then
    printf 'Install the locked UI dependencies with pnpm install --frozen-lockfile in ui/.\n' >&2
    exit 1
fi

visual_args=()
if [[ "$mode" == ui-browser-quick ]]; then
    visual_args+=(--grep @quick)
    unset KNOWLEDGE_VISUAL_REFERENCE
fi

status=0
KNOWLEDGE_VISUAL_OUTPUT="$out/visual" PLAYWRIGHT_HTML_OUTPUT_DIR="$out/visual-report" \
    ./node_modules/.bin/playwright test -c playwright.visual.config.ts \
    --reporter=line,html --forbid-only --update-snapshots=none "${visual_args[@]}" || status=$?

if [[ "$mode" == ui-browser-full ]]; then
    geometry_status=0
    KNOWLEDGE_GEOMETRY_CI=1 KNOWLEDGE_GEOMETRY_STRICT_ANCHOR=1 \
        PLAYWRIGHT_HTML_OUTPUT_DIR="$out/geometry-report" \
        ./node_modules/.bin/playwright test --project=knowledge-geometry --workers=1 \
        --output="$out/geometry" --reporter=line,html --forbid-only --update-snapshots=none || geometry_status=$?
    if (( status == 0 )); then status=$geometry_status; fi
fi

printf 'UI browser artifacts: %s (status %d)\n' "$out" "$status"
}; exit "$status"
