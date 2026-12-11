import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'

import type { KnowledgeImportResult, KnowledgeImportRun } from '../api/use-knowledge-import-run'
import { KnowledgeImportRunPanel } from './KnowledgeImportRunPanel'

/**
 * Every field the import reports, each a value of its own. The annotation is what keeps this
 * complete: a field added to `KnowledgeImportResult` (held to the proto by
 * `tests/unit/test_contracts/test_every_run_state_reaches_the_screen.py`) fails to compile here
 * until the fixture carries it — and then the test below fails until the panel shows it.
 */
const RESULT: KnowledgeImportResult = {
  imported_conventions: 101,
  imported_knowledge: 102,
  renamed_conventions: 103,
  renamed_knowledge: 104,
  placeholder_users_created: 105,
  missing_authors: 106,
  unchanged_conventions: 107,
  unchanged_knowledge: 108,
  adopted_conventions: 109,
  adopted_knowledge: 110,
  indexed_knowledge: 111,
  index_failures: 112,
  relinked_knowledge: 113,
  knowledge_links: 114,
  relinked_conventions: 115,
  convention_links: 116,
  link_failures: 117,
  knowledge_cited_links: 121,
  repositories_named: true,
  repository_renames: { keycloak: 'keycloak-bench' },
  unmapped_repositories: ['docs'],
  references_rewritten: 118,
  references_kept_both: 119,
  references_left_on_unmapped: 120,
  revisions_written: 122,
  revisions_not_replayed: 123,
  revisions_unplaced: 124,
}

function run(overrides: Partial<KnowledgeImportRun>): KnowledgeImportRun {
  return {
    run_id: 'r1', state: 'RUNNING', kind: 'import', phase: 'importing', entries_done: 0,
    entries_total: 0, result: null, copy: null, failure_reason: '', ...overrides,
  }
}

describe('KnowledgeImportRunPanel', () => {
  it('shows every value a finished import reports', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'COMPLETED', entries_done: 3361, entries_total: 3361, result: RESULT })} />)
    // Text nodes joined with a space: `textContent` runs table cells together ("101102").
    const panel = screen.getByTestId('knowledge-import-run')
    const walker = document.createTreeWalker(panel, NodeFilter.SHOW_TEXT)
    const pieces: string[] = []
    while (walker.nextNode()) pieces.push(walker.currentNode.textContent ?? '')
    const text = pieces.join(' ')
    for (const [field, value] of Object.entries(RESULT)) {
      if (typeof value === 'number') {
        expect(text, field).toMatch(new RegExp(`\\b${value}\\b`))
      }
    }
    expect(panel.textContent).toContain('keycloak to keycloak-bench')
    expect(panel.textContent).toContain('No repository here matches docs')
    expect(panel.textContent).toContain('Import finished: 3,361 entries handled')
  })

  it('does not say the names match when a repository found no match', () => {
    // Measured live 2026-10-23 (a copy into a project without code): the panel said both
    // "Repository names match this project" and "No repository here matches keycloak-bench".
    render(
      <KnowledgeImportRunPanel
        run={run({ state: 'COMPLETED', result: { ...RESULT, repository_renames: {}, unmapped_repositories: ['keycloak-bench'] } })}
      />,
    )
    const panel = screen.getByTestId('knowledge-import-run')
    expect(panel).toHaveTextContent('No repository here matches keycloak-bench')
    expect(panel).not.toHaveTextContent(/names match this project/)
  })

  it('says the names match only when every repository did', () => {
    render(
      <KnowledgeImportRunPanel
        run={run({ state: 'COMPLETED', result: { ...RESULT, repository_renames: {}, unmapped_repositories: [] } })}
      />,
    )
    expect(screen.getByTestId('knowledge-import-run')).toHaveTextContent('Repository names match this project')
  })

  it('names the entries checked against code, not "bound", so zero links reads as zero', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'COMPLETED', result: { ...RESULT, knowledge_links: 0 } })} />)
    const panel = screen.getByTestId('knowledge-import-run')
    expect(panel).toHaveTextContent('Checked against code')
    expect(panel).not.toHaveTextContent('Bound to code')
  })

  it('says a bundle without repository names was imported as written', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'COMPLETED', result: { ...RESULT, repositories_named: false } })} />)
    expect(screen.getByText(/does not name its repositories/)).toBeInTheDocument()
  })

  it('says what became of the branch texts the bundle carried, the ones left out as a warning', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'COMPLETED', result: RESULT })} />)
    const line = screen.getByTestId('knowledge-import-revisions')
    expect(line).toHaveTextContent(
      'Branch texts of the entries (revisions): 122 written, 123 not replayed because their entry was already here',
    )
    expect(screen.getByText(/124 left out because none of their branches is in this project/)).toHaveClass(
      'text-amber-700',
    )
  })

  it('says none were left out when every branch text found its branch', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'COMPLETED', result: { ...RESULT, revisions_unplaced: 0 } })} />)
    const line = screen.getByTestId('knowledge-import-revisions')
    expect(line).toHaveTextContent('none left out')
    expect(line).not.toHaveTextContent('left out because')
  })

  it('says nothing of branch texts when the bundle carried none', () => {
    render(
      <KnowledgeImportRunPanel
        run={run({
          state: 'COMPLETED',
          result: { ...RESULT, revisions_written: 0, revisions_not_replayed: 0, revisions_unplaced: 0 },
        })}
      />,
    )
    expect(screen.queryByTestId('knowledge-import-revisions')).not.toBeInTheDocument()
    expect(screen.getByTestId('knowledge-import-run')).not.toHaveTextContent(/revisions/)
  })

  it('shows what a finished copy did with its selection', () => {
    render(
      <KnowledgeImportRunPanel
        run={run({
          state: 'COMPLETED', kind: 'copy', result: RESULT,
          copy: { copied: 2, updated: 3, overwritten: 4, skipped: 5, adopted: 6, unchanged: 7 },
        })}
      />,
    )
    expect(screen.getByText(/2 copied, 3 updated, 7 already up to date, 6 merged into an identical entry, 4 overwritten, 5 skipped/)).toBeInTheDocument()
  })

  it('counts entries while running, and says the page may be left', () => {
    render(<KnowledgeImportRunPanel run={run({ entries_done: 1640, entries_total: 3361 })} />)
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent('1,640 of 3,361 entries')
    expect(status).toHaveTextContent('you can leave this page')
  })

  it('names the cause of a failed run and how to finish it', () => {
    render(
      <KnowledgeImportRunPanel
        run={run({
          state: 'FAILED', entries_done: 1640, entries_total: 3361,
          failure_reason: 'the knowledge import did not complete: graph down',
        })}
      />,
    )
    expect(screen.getByText('Import stopped at 1,640 of 3,361 entries')).toBeInTheDocument()
    expect(screen.getByText('the knowledge import did not complete: graph down')).toBeInTheDocument()
    expect(screen.getByText(/same file or selection to finish/)).toBeInTheDocument()
  })

  it('does not call an undetermined run a failure', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'UNDETERMINED', failure_reason: 'cancelled' })} />)
    expect(screen.getByText(/ended without a verdict/)).toBeInTheDocument()
  })

  it('says what to do when the service has no record of the run', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'UNKNOWN', run_id: '' })} />)
    expect(screen.getByText(/no record of this run/)).toBeInTheDocument()
  })

  it('names a state it does not know rather than drawing nothing', () => {
    render(<KnowledgeImportRunPanel run={run({ state: 'PAUSED' })} />)
    expect(screen.getByTestId('knowledge-import-run')).toHaveTextContent('does not know: PAUSED.')
  })
})
