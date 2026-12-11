import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { LogOutput } from './LogOutput'

describe('LogOutput', () => {
  it('keeps unbreakable tokens inside the box instead of letting them overflow', () => {
    // A backend error message routinely carries a URL or an absolute path with
    // no spaces in it. Without `wrap-anywhere` the browser refuses to break the
    // token and it runs past the card, off the right edge of the page.
    render(
      <LogOutput data-testid="log">
        {'http://sonarqube:9000/api/measures/component_tree?component=ai_council&metricKeys=ncloc%2Ccomplexity'}
      </LogOutput>,
    )
    const el = screen.getByTestId('log')
    expect(el.className).toContain('wrap-anywhere')
  })

  it('scrolls a long dump rather than growing the page', () => {
    render(<LogOutput data-testid="log">{'line\n'.repeat(200)}</LogOutput>)
    const el = screen.getByTestId('log')
    expect(el.className).toContain('overflow-y-auto')
    expect(el.className).toMatch(/max-h-/)
  })

  it('preserves the line breaks the backend wrote', () => {
    render(<LogOutput data-testid="log">{'Build FAILED.\n2 Error(s)'}</LogOutput>)
    const el = screen.getByTestId('log')
    expect(el.className).toContain('whitespace-pre-wrap')
    expect(el.textContent).toBe('Build FAILED.\n2 Error(s)')
  })

  it('caps the height lower when a caller asks for it', () => {
    render(
      <LogOutput data-testid="log" className="max-h-32">
        {'short'}
      </LogOutput>,
    )
    // The default cap must be *gone*, not merely joined by the override —
    // asserting only that max-h-32 is present passes even when the two classes
    // fight and the default wins.
    const el = screen.getByTestId('log')
    expect(el.className).toContain('max-h-32')
    expect(el.className).not.toContain('max-h-64')
  })

  it('drops its own chrome under the inherit tone', () => {
    // Used inside an already tone-coloured banner, where a second box would
    // draw a border on top of a border.
    render(
      <LogOutput data-testid="log" tone="inherit">
        {'inside a banner'}
      </LogOutput>,
    )
    const el = screen.getByTestId('log')
    expect(el.className).toContain('bg-transparent')
    expect(el.className).not.toContain('bg-muted/50')
  })

  it('is reachable and named for a keyboard or screen-reader user', () => {
    // A scroll container the keyboard cannot focus is a dead end.
    render(<LogOutput label="Analysis error output">{'line\n'.repeat(100)}</LogOutput>)
    const el = screen.getByRole('region', { name: 'Analysis error output' })
    expect(el).toHaveAttribute('tabindex', '0')
  })
})
