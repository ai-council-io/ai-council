import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import type { AnalysedUnit, AnalysisSource, MeasureItem } from '@/types/api'

// ExternalMeasures renders CoverageNotice, which reads the project's languages.
vi.mock('@/features/projects/api/use-project', () => ({
  useProject: () => ({ data: { languages: [] } }),
}))

import { ExternalMeasures } from './ExternalMeasures'

const SONAR: AnalysisSource = {
  source_id: 'sonarqube', name: 'SonarQube', kind: 'external',
  edition: 'community', finding_count: 0,
}

function m(metric_key: string, value: string): MeasureItem {
  return { metric_key, value, unit: null }
}

describe('ExternalMeasures', () => {
  it('formats each metric kind correctly', () => {
    render(
      <ExternalMeasures
        source={SONAR}
        projectId="p1"
        analyses={[]}
        current={null}
        measures={[
          m('ncloc', '92717'),
          m('coverage', '73.5'),
          m('duplicated_lines_density', '0.7'),
          m('reliability_rating', '3.0'),
          m('security_rating', '5.0'),
          m('sqale_index', '3346'),
        ]}
      />,
    )
    expect(screen.getByText('SonarQube · Project Metrics')).toBeInTheDocument()
    expect(screen.getByText('92,717')).toBeInTheDocument() // int with separators
    expect(screen.getByText('73.5%')).toBeInTheDocument() // percent
    expect(screen.getByText('0.7%')).toBeInTheDocument()
    expect(screen.getByText('C')).toBeInTheDocument() // reliability_rating 3 → C
    expect(screen.getByText('E')).toBeInTheDocument() // security_rating 5 → E
    expect(screen.getByText('6d 7h')).toBeInTheDocument() // sqale_index 3346 min
  })

  it('labels known metrics with friendly names', () => {
    render(<ExternalMeasures source={SONAR} projectId="p1" analyses={[]} current={null} measures={[m('ncloc', '10')]} />)
    expect(screen.getByText('Lines of Code')).toBeInTheDocument()
  })

  it('shows the maintainability rating as its letter, like the health score does', () => {
    render(<ExternalMeasures source={SONAR} projectId="p1" analyses={[]} current={null} measures={[m('sqale_rating', '1.0')]} />)

    expect(screen.getByTestId('measure-sqale_rating')).toHaveTextContent(/^MaintainabilityA$/)
  })

  it('reads a language distribution most lines first, and lets it wrap inside its tile', () => {
    // Unwrapped, this value ran across the next tile and covered the Reliability letter.
    render(
      <ExternalMeasures
        source={SONAR} projectId="p1" analyses={[]} current={null}
        measures={[m('ncloc_language_distribution', 'js=1131;py=603628;ts=119816')]}
      />,
    )

    const tile = screen.getByTestId('measure-ncloc_language_distribution')
    expect(tile).toHaveTextContent('Lines by languagepy 603,628 · ts 119,816 · js 1,131')
    expect(tile.className).toMatch(/\bmin-w-0\b/)
    expect(tile.lastElementChild!.className).toMatch(/overflow-wrap:anywhere/)
  })

  it('shows a distribution it cannot read as the source wrote it', () => {
    render(
      <ExternalMeasures
        source={SONAR} projectId="p1" analyses={[]} current={null}
        measures={[m('ncloc_language_distribution', 'py=lots')]}
      />,
    )

    expect(screen.getByTestId('measure-ncloc_language_distribution')).toHaveTextContent('py=lots')
  })

  it('renders nothing when there are no measures', () => {
    const { container } = render(
      <ExternalMeasures source={SONAR} projectId="p1" analyses={[]} current={null} measures={[]} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  describe('which code the metrics describe (2026-10-21)', () => {
    const UNIT: AnalysedUnit = {
      scan_unit: 'ai-council', revision: '0123456789abcdef0123456789abcdef01234567',
      analyzed_at: '2026-08-21T00:30:00+0000', pulled_at: '2026-08-21T00:32:40.563Z',
    }

    function line(current: boolean | null, unit = UNIT) {
      render(
        <ExternalMeasures
          source={SONAR} projectId="p1" analyses={[unit]} current={current}
          measures={[m('reliability_rating', '5.0')]}
        />,
      )
      return screen.getByTestId('external-measures-analysis')
    }

    it('names a scan of another commit, with its commit, in a warning tone', () => {
      const text = line(false)

      expect(text).toHaveTextContent(/SonarQube scan of another commit \(0123456\), scanned/)
      expect(text.className).toMatch(/text-amber-600/)
    })

    it('reads a +0000 offset as a date, not as "Invalid Date"', () => {
      expect(line(true)).toHaveTextContent(/scanned \w{3} \d{1,2}, 2026|scanned \d{1,2} \w{3} 2026/)
    })

    it('falls back to the date Council read it when the source gave none', () => {
      const text = line(null, { ...UNIT, revision: null, analyzed_at: null })

      expect(text).toHaveTextContent(/scan of an unknown commit, read/)
      expect(text.className).not.toMatch(/text-amber/)
    })
  })
})
