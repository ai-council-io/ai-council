import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { SourceSection } from './SourceSection'
import type { EntityContextResponse, EntityInfo } from '@/types/api'

/**
 * Until 2026-11-19 the Code screen drew no "Source" card whenever an entity's source did not arrive,
 * whatever the reason — a file gone from disk, a parser that did not answer, the graph defect of that
 * day. A missing card read as "this has no code". The card now says why, and stays away only from an
 * entity that has no file of its own.
 */

vi.mock('@/components/common/SyntaxHighlight', () => ({
  SyntaxHighlight: ({ code }: { code: string }) => <pre data-testid="highlighted">{code}</pre>,
}))

const entity: EntityInfo = {
  fqn: 'p::file/ai-council/pkg/gone.py',
  name: 'gone.py',
  node_type: 'File',
  properties: {},
  file_path: 'ai-council/pkg/gone.py',
  start_line: 1,
}

function context(source: Partial<EntityContextResponse>): EntityContextResponse {
  return {
    entity, breadcrumb: [], dependencies: [], dependents: [], children: [], smells: [], patterns: [],
    arch_group: null, source_snippet: null, ...source,
  }
}

describe('SourceSection says what the Code screen could show', () => {
  it('shows the source and how many lines it is', () => {
    render(<SourceSection context={context({ source_snippet: 'a = 1\nb = 2', source_total_lines: 2 })} entity={entity} />)

    expect(screen.getByTestId('highlighted')).toHaveTextContent('a = 1')
    expect(screen.getByText('2 lines')).toBeInTheDocument()
    expect(screen.queryByTestId('source-unavailable')).not.toBeInTheDocument()
  })

  it('says why the source could not be shown, in the server\'s words', () => {
    const reason = 'pkg/gone.py is not on disk in /projects/ai_council — it was moved or deleted'
    render(<SourceSection context={context({ source_unavailable_reason: reason })} entity={entity} />)

    const notice = screen.getByTestId('source-unavailable')
    expect(notice).toHaveTextContent('Source unavailable')
    expect(notice).toHaveTextContent(reason)
    expect(screen.queryByTestId('highlighted')).not.toBeInTheDocument()
  })

  it('counts a one-line file as one line', () => {
    render(<SourceSection context={context({ source_snippet: 'a = 1', source_total_lines: 1 })} entity={entity} />)

    expect(screen.getByText('1 line')).toBeInTheDocument()
  })

  it('says an empty file is empty', () => {
    render(<SourceSection context={context({ source_snippet: '', source_total_lines: 0 })} entity={entity} />)

    expect(screen.getByText('The file is empty.')).toBeInTheDocument()
  })

  it('draws nothing for an entity with no file of its own (control)', () => {
    const directory: EntityInfo = { ...entity, node_type: 'Directory', file_path: null, start_line: null }
    const { container } = render(<SourceSection context={context({ entity: directory })} entity={directory} />)

    expect(container).toBeEmptyDOMElement()
  })
})
