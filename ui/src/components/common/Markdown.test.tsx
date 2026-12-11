import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { Markdown } from './Markdown'

// The diagram engine (mermaid, ELK) is tested in lib/diagram; here it only has to draw something.
const { renderDiagram } = vi.hoisted(() => ({ renderDiagram: vi.fn() }))
vi.mock('@/lib/diagram/engine', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/diagram/engine')>()),
  renderDiagram,
}))

describe('Markdown', () => {
  it('renders plain text', () => {
    render(<Markdown content="Hello world" />)
    expect(screen.getByText('Hello world')).toBeInTheDocument()
  })

  it('renders bold text', () => {
    render(<Markdown content="**bold text**" />)
    expect(screen.getByText('bold text')).toBeInTheDocument()
    expect(screen.getByText('bold text').tagName).toBe('STRONG')
  })

  it('renders inline code', () => {
    render(<Markdown content="Use `console.log` for debugging" />)
    const code = screen.getByText('console.log')
    expect(code.tagName).toBe('CODE')
  })

  it('draws inline code as its chip alone, without the typography plugin’s backticks and bold', () => {
    // jsdom computes no pseudo-elements, so what is pinned is the contract: the
    // chip switches the plugin's `::before`/`::after` and weight off. Seen in a
    // real browser 2026-09-24 without it: "`name`" in bold inside every chip.
    render(<Markdown content="Use `console.log` for debugging" />)
    const classes = screen.getByText('console.log').className.split(/\s+/)
    expect(classes).toEqual(
      expect.arrayContaining(['before:content-none', 'after:content-none', 'font-normal']),
    )
  })

  it('lets a long identifier break inside its chip rather than run past the column', () => {
    // A path has no space to break at, so on a phone it ran 7 px past the review
    // panel (measured 2026-09-24, 390 px). The chip may break anywhere, and a broken
    // chip keeps its padding and corners on both lines. Proven by the geometry probe
    // in a real browser; pinned here as the contract.
    render(<Markdown content="Move it to `src/git_test_cli/follow_pass_probe_2.py` today" />)
    const classes = screen.getByText('src/git_test_cli/follow_pass_probe_2.py').className.split(/\s+/)
    expect(classes).toEqual(expect.arrayContaining(['[overflow-wrap:anywhere]', 'box-decoration-clone']))
  })

  it('lets a bare URL break anywhere rather than widen its column', () => {
    // A URL is one unbroken word: a knowledge panel at 390 px scrolled sideways on one link
    // (measured 2026-10-08). Proven by the geometry probe in a real browser; pinned here as the contract.
    render(<Markdown content="See https://www.keycloak.org/nightly/operator/rolling-updates.html for it" />)
    const link = screen.getByRole('link', { name: 'https://www.keycloak.org/nightly/operator/rolling-updates.html' })
    expect(link.className.split(/\s+/)).toContain('[overflow-wrap:anywhere]')
  })

  it('renders links with target _blank', () => {
    render(<Markdown content="[Click here](https://example.com)" />)
    const link = screen.getByText('Click here')
    expect(link.tagName).toBe('A')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('renders code blocks with copy button', () => {
    render(<Markdown content={'```python\nprint("hello")\n```'} />)
    expect(screen.getByText('Copy')).toBeInTheDocument()
    expect(screen.getByText('python')).toBeInTheDocument()
  })

  it('renders headings', () => {
    render(<Markdown content={'# Title\n\nParagraph text'} />)
    expect(screen.getByText('Title')).toBeInTheDocument()
    expect(screen.getByText('Title').tagName).toBe('H1')
  })

  // react-markdown uses each renderer in `components` as an element type. A renderer object
  // built anew on every render is a new component type every render, so React unmounted and
  // remounted every code block whenever anything above re-rendered: each diagram was laid out
  // again from scratch (ELK, up to half a second) and an open full-screen view closed.
  it('keeps a diagram mounted, and drawn once, when the page around it re-renders', async () => {
    renderDiagram.mockResolvedValue({
      svg: '<svg id="mmd-render-1" data-testid="mmd-render-1" width="100%" viewBox="0 0 400 200"></svg>',
      id: 'mmd-render-1',
      width: 400,
      height: 200,
      layout: 'elk',
    })
    const content = '```mermaid\ngraph TD; A-->B\n```'
    const { rerender } = render(<Markdown content={content} />, { wrapper: TooltipProvider })
    const figure = (await screen.findByTestId('mmd-render-1')).closest('figure')

    rerender(<Markdown content={content} className="mt-2" />)

    expect(screen.getByTestId('mmd-render-1').closest('figure')).toBe(figure)
    expect(renderDiagram).toHaveBeenCalledTimes(1)
  })

  it('keeps a code block, and what it was showing, when the page around it re-renders', () => {
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: vi.fn() }, configurable: true })
    const content = '```python\nprint("hello")\n```'
    const { rerender } = render(<Markdown content={content} />)
    fireEvent.click(screen.getByText('Copy'))
    expect(screen.getByText('Copied')).toBeInTheDocument()

    rerender(<Markdown content={content} className="mt-2" />)

    expect(screen.getByText('Copied')).toBeInTheDocument()
    Reflect.deleteProperty(navigator, 'clipboard')
  })
})
