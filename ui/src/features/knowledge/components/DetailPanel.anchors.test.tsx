/**
 * "Not evaluated" must not render as "checked and clean".
 *
 * `resolve_pattern_bindings` on the graph side no longer measures an anchor while a reader is
 * waiting: counting a pattern's matches is a regex over every entity in the project, and on
 * 2026-09-07 eleven of those scans ran concurrently on the live installation, took Neo4j to
 * 89 % of its heap and opened the gateway's graph breaker — every knowledge WRITE answered 503
 * for ~30 s. An anchor neither the edges nor a stored verdict explains now arrives here as
 * `unknown` / `matched: -1`, and on an entry written before verdicts were recorded that is
 * every anchor it has.
 *
 * Which makes this panel the surface where the honesty is either kept or lost. `unknown` used
 * to map to `null` in ANCHOR_STATE — no badge tone, no label, no line — so it rendered
 * character-for-character like a healthy `linked` anchor. That is the shape this project
 * forbids: a population nothing measured, presented as the healthiest one on the page.
 *
 * Both tests below were seen red against that version: the first found no "not evaluated"
 * text, the second (the control) is the reason the count is two counts rather than one.
 */
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import { DetailPanel } from './DetailPanel'
import type { KnowledgeDetail, PatternBinding } from '@/types/api'

function detailWith(
  patterns: string[],
  bindings: PatternBinding[],
): KnowledgeDetail {
  return {
    fqn: 'knowledge/note/x',
    type: 'note',
    title: 'An entry written before verdicts were recorded',
    content: 'body',
    format: 'markdown',
    tags: [],
    affected_patterns: patterns,
    created_at: null,
    updated_at: null,
    pattern_bindings: bindings,
  }
}

function renderPanel(detail: KnowledgeDetail) {
  render(
    <TooltipProvider>
      <DetailPanel
        detail={detail}
        isLoading={false}
        isDeleted={false}
        editing={false}
        isSaving={false}
        onClose={() => {}}
        onStartEdit={() => {}}
        onCancelEdit={() => {}}
        onSave={() => {}}
        onDelete={() => {}}
        onRestore={() => {}}
      />
    </TooltipProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Details' }))
}

describe('anchors nothing has evaluated', () => {
  it('says so on the badge and in its own line, and does not strike the pattern through', () => {
    renderPanel(
      detailWith(
        ['CouncilAgent'],
        [{ pattern: 'CouncilAgent', matched: -1, verdict: 'unknown' }],
      ),
    )

    expect(screen.getByText('not evaluated')).toBeInTheDocument()
    expect(
      screen.getByText(/1 of 1 anchors have not been evaluated/),
    ).toBeInTheDocument()

    // A strike-through is the vocabulary for "this anchor is broken". Nothing here is known
    // to be broken, so the pattern must read as ordinary text.
    expect(screen.getByText('CouncilAgent').className).not.toContain('line-through')
  })

  it('is not counted among the anchors that reach no code', () => {
    // The control, and the reason `dead` and `unevaluated` are two counts. With one count the
    // warning below would read "2 of 2 anchors reach no code" — a measurement claimed about an
    // anchor nothing measured, which sends its author to repair working text.
    renderPanel(
      detailWith(
        ['Gone', 'NeverLookedAt'],
        [
          { pattern: 'Gone', matched: 0, verdict: 'no_match' },
          { pattern: 'NeverLookedAt', matched: -1, verdict: 'unknown' },
        ],
      ),
    )

    expect(screen.getByText(/1 of 2 anchors reach no code/)).toBeInTheDocument()
    expect(
      screen.getByText(/1 of 2 anchors have not been evaluated/),
    ).toBeInTheDocument()
    expect(screen.getByText('Gone').className).toContain('line-through')
  })
})

describe('anchors whose edges a re-analysis severed', () => {
  // The pattern is right — it bound when the entry was written — and the repair is to save the
  // entry unchanged. Counted among "reach no code … Edit the patterns to fix it" it was told the
  // opposite of its own tooltip, and graph-service does not count it dead either
  // (`PatternBinding.is_dead`).
  it('is not struck through, not told to edit the pattern, and says saving re-links it', () => {
    renderPanel(
      detailWith(
        ['Kept', 'Gone'],
        [
          { pattern: 'Kept', matched: 4, verdict: 'severed' },
          { pattern: 'Gone', matched: 0, verdict: 'no_match' },
        ],
      ),
    )

    expect(screen.getByText('edges lost')).toBeInTheDocument()
    expect(screen.getByText('Kept').className).not.toContain('line-through')
    expect(
      screen.getByText(/1 of 2 anchors lost their edges .* saving this entry unchanged re-links/),
    ).toBeInTheDocument()
    // The control: the real miss keeps its own count and its strike-through.
    expect(screen.getByText(/1 of 2 anchors reach no code/)).toBeInTheDocument()
    expect(screen.getByText('Gone').className).toContain('line-through')
  })
})

describe('anchors whose file exists only on a branch', () => {
  // Production, 2026-09-22: three anchors on files of branch PROJ-10454 were struck through and
  // counted in "reach no code … Edit the patterns to fix it" — advice to repair patterns that
  // were right. graph-service now records the branch beside the `no_match` verdict.
  it('names the branch, is not struck through, and is not told to edit the pattern', () => {
    renderPanel(
      detailWith(
        ['crm_report_builder.py', 'Gone'],
        [
          { pattern: 'crm_report_builder.py', matched: 0, verdict: 'no_match', on_branches: ['PROJ-10454'] },
          { pattern: 'Gone', matched: 0, verdict: 'no_match' },
        ],
      ),
    )

    expect(screen.getByText('on a branch only')).toBeInTheDocument()
    expect(screen.getByText('crm_report_builder.py').className).not.toContain('line-through')
    expect(
      screen.getByText(/1 of 2 anchors point at code that exists only on a branch \(PROJ-10454\)/),
    ).toBeInTheDocument()
    // The control: the real miss keeps its own count and its strike-through.
    expect(screen.getByText(/1 of 2 anchors reach no code/)).toBeInTheDocument()
    expect(screen.getByText('Gone').className).toContain('line-through')
  })
})

describe('a path anchor that names no file', () => {
  // Defect eb3d62c3 (keycloak, 2026-11-16): `services/.../OAuth2GrantType.java` read "no match",
  // and its author concluded a path cannot anchor a Java file — the file lives in
  // `server-spi-private/...`. graph-service now says where files of that name lie (`elsewhere`).
  const wrong = 'services/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java'
  const right =
    'keycloak/server-spi-private/src/main/java/org/keycloak/protocol/oidc/grants/OAuth2GrantType.java'

  it('names the place of the file of that name beside the warning', () => {
    renderPanel(
      detailWith([wrong], [{ pattern: wrong, matched: 0, verdict: 'no_match', elsewhere: [right] }]),
    )

    expect(screen.getByText(/1 of 1 anchors reach no code/)).toBeInTheDocument()
    expect(screen.getByText(/no file at this path; a file of this name is at/)).toBeInTheDocument()
    expect(screen.getByText(right)).toBeInTheDocument()
  })

  it('says nothing more when no file of that name was found', () => {
    // The control: the line exists only when there is a place to name.
    renderPanel(detailWith([wrong], [{ pattern: wrong, matched: 0, verdict: 'no_match' }]))

    expect(screen.queryByText(/a file of this name is at/)).not.toBeInTheDocument()
  })
})
