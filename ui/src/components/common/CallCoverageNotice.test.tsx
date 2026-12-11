import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { CallCoverageNotice } from './CallCoverageNotice'
import type { CallCoverage } from '@/types/api'

/**
 * What a missing call edge means, per language (ADR-158). The server writes the sentence; the notice
 * decides only how it is set: one row per language, named the way the rest of the product names it,
 * and a language whose calls are not built at all marked apart from one whose calls are exact — the
 * first is "calls nothing" at a glance unless it says otherwise.
 */

const JAVA: CallCoverage = {
  language: 'java',
  coverage: 'exact',
  note:
    "java: a call edge is drawn where the language's own rules name the function; where they leave several declarations of one name the call could reach (overloads of one arity, a global name declared in several files), an edge goes to each, marked `candidates` and INFERRED. A call they could not resolve has no edge, so a missing edge does not mean there is no call.",
}
const CPP: CallCoverage = {
  language: 'cpp',
  coverage: 'not_built',
  note: 'cpp: the analysis builds no call edges, so no call appears here for this language.',
}

describe('CallCoverageNotice', () => {
  it('renders nothing when the answer read no calls', () => {
    const { container: none } = render(<CallCoverageNotice coverage={undefined} />)
    const { container: empty } = render(<CallCoverageNotice coverage={[]} />)

    expect(none).toBeEmptyDOMElement()
    expect(empty).toBeEmptyDOMElement()
  })

  it('names each language as the product does and carries the server sentence without repeating the name', () => {
    render(<CallCoverageNotice coverage={[JAVA, CPP]} />)

    const rows = screen.getAllByRole('listitem')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('Java')
    expect(rows[0]).toHaveTextContent('a missing edge does not mean there is no call')
    expect(rows[0]).not.toHaveTextContent('java:')
    expect(rows[1]).toHaveTextContent('C++')
  })

  it('marks a language without call edges apart from an exact one, in words as well as colour', () => {
    render(<CallCoverageNotice coverage={[JAVA, CPP]} />)

    const [java, cpp] = screen.getAllByRole('listitem')
    expect(java).toHaveAttribute('data-coverage', 'exact')
    expect(cpp).toHaveAttribute('data-coverage', 'not_built')
    expect(cpp).toHaveTextContent('calls not built')
    expect(java).toHaveTextContent('exact calls')
  })
})
