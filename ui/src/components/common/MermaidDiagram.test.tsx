import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { TooltipProvider } from '@/components/ui/tooltip'
import { DiagramError, type RenderedDiagram } from '@/lib/diagram/engine'
import { MermaidDiagram } from './MermaidDiagram'

// The engine (mermaid, the theme, the layout) is tested on its own in lib/diagram; here it is
// replaced by a stand-in so each test decides what the drawing, or the failure, is.
const { renderDiagram } = vi.hoisted(() => ({ renderDiagram: vi.fn() }))
vi.mock('@/lib/diagram/engine', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/diagram/engine')>()),
  renderDiagram,
}))

function drawing(id: string, inner = '', width = 400, height = 200): RenderedDiagram {
  return {
    svg: `<svg id="${id}" data-testid="${id}" width="100%" viewBox="0 0 ${width} ${height}"><marker id="${id}_arrow"/>${inner}</svg>`,
    id,
    width,
    height,
    layout: 'elk',
  }
}

/**
 * A ResizeObserver the test can make report. The global stub in test/setup.ts never reports,
 * so anything that happens only when a size arrives would otherwise go unexercised here.
 */
class ReportingResizeObserver {
  static all: ReportingResizeObserver[] = []
  targets: Element[] = []
  readonly callback: ResizeObserverCallback
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback
    ReportingResizeObserver.all.push(this)
  }
  observe(target: Element) {
    this.targets.push(target)
  }
  unobserve(target: Element) {
    this.targets = this.targets.filter((t) => t !== target)
  }
  disconnect() {
    this.targets = []
  }
  /** Report a size for `target` to every observer still watching it; false when none is. */
  static report(target: Element, width: number, height: number): boolean {
    const watching = ReportingResizeObserver.all.filter((o) => o.targets.includes(target))
    const entry = { target, contentRect: { width, height } } as unknown as ResizeObserverEntry
    act(() => watching.forEach((o) => o.callback([entry], o as unknown as ResizeObserver)))
    return watching.length > 0
  }
}

const wrapper = ({ children }: { children: ReactNode }) => <TooltipProvider>{children}</TooltipProvider>
const show = (ui: ReactNode) => render(ui, { wrapper })

/** The full-screen drawing area, and what the viewer shows as its zoom. */
const viewport = (dialog: HTMLElement) => within(dialog).getByLabelText(/^Diagram — drag to move/)
const zoomLabel = (dialog: HTMLElement) => within(dialog).getByRole('button', { name: 'Actual size' })

beforeEach(() => {
  renderDiagram.mockReset()
  ReportingResizeObserver.all = []
})

afterEach(() => {
  // Unmount before touching the theme: vitest runs this hook BEFORE Testing Library's own
  // cleanup, and a diagram still mounted would take the class change as a theme switch and draw
  // again — into the next test.
  cleanup()
  document.documentElement.classList.remove('dark')
  Reflect.deleteProperty(navigator, 'clipboard')
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('MermaidDiagram', () => {
  it('draws what the engine drew, after saying it is drawing', async () => {
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    show(<MermaidDiagram chart={'graph TD; A-->B\n'} />)

    // Said where a person reads it, not only to a screen reader: the `sr-only` line it replaced
    // left an empty grey block on screen while the engine arrived (ADR-203).
    const status = screen.getByRole('status')
    expect(status).toHaveTextContent('Drawing diagram…')
    expect(status.querySelector('.sr-only')).toBeNull()
    expect(await screen.findByTestId('mmd-render-1')).toBeInTheDocument()
    expect(screen.queryByRole('status')).toBeNull()
    expect(renderDiagram).toHaveBeenCalledWith('graph TD; A-->B', 'light')
  })

  it('asks for nothing when there is nothing to draw', () => {
    show(<MermaidDiagram chart="   " />)
    expect(renderDiagram).not.toHaveBeenCalled()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('draws again when the app switches theme, keeping the old drawing up meanwhile', async () => {
    let finishDark!: (d: RenderedDiagram) => void
    renderDiagram.mockResolvedValueOnce(drawing('mmd-render-1'))
    renderDiagram.mockImplementationOnce(() => new Promise<RenderedDiagram>((resolve) => (finishDark = resolve)))
    show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')

    act(() => document.documentElement.classList.add('dark'))

    await waitFor(() => expect(renderDiagram).toHaveBeenLastCalledWith('graph TD; A-->B', 'dark'))
    expect(screen.getByTestId('mmd-render-1')).toBeInTheDocument()
    expect(screen.queryByRole('status')).toBeNull()
    await act(async () => finishDark(drawing('mmd-render-2')))
    expect(await screen.findByTestId('mmd-render-2')).toBeInTheDocument()
    expect(screen.queryByTestId('mmd-render-1')).toBeNull()
  })

  it("names mermaid's own parse error, with the source beneath it", async () => {
    renderDiagram.mockRejectedValue(new DiagramError('parse', 'Parse error on line 2: unexpected token'))
    show(<MermaidDiagram chart="graph TD; A--" />)

    expect(await screen.findByText('Mermaid parse error')).toBeInTheDocument()
    expect(screen.getByText('Parse error on line 2: unexpected token')).toBeInTheDocument()
    expect(screen.getByText('graph TD; A--')).toBeInTheDocument()
  })

  it('tells a renderer that never arrived apart from a broken diagram', async () => {
    renderDiagram.mockRejectedValue(new DiagramError('load', 'Failed to fetch dynamically imported module: /assets/mermaid.core.js'))
    show(<MermaidDiagram chart="graph TD; A-->B" />)

    expect(await screen.findByText('The diagram renderer did not load')).toBeInTheDocument()
    expect(screen.getByText(/Reload the page/)).toBeInTheDocument()
    expect(screen.queryByText('Mermaid parse error')).toBeNull()
    expect(screen.getByText('graph TD; A-->B')).toBeInTheDocument()
  })

  it('names a diagram that parses but could not be drawn, with the cause', async () => {
    renderDiagram.mockRejectedValue(new DiagramError('render', 'Cannot read properties of undefined'))
    show(<MermaidDiagram chart="graph TD; A-->B" />)

    expect(await screen.findByText('The diagram could not be drawn')).toBeInTheDocument()
    expect(screen.getByText('Cannot read properties of undefined')).toBeInTheDocument()
  })

  it('copies the source as the author wrote it, not as it was drawn', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    const chart = 'flowchart LR\n  A["claude --resume <id>"]'
    show(<MermaidDiagram chart={chart} />)
    await screen.findByTestId('mmd-render-1')

    fireEvent.click(screen.getByRole('button', { name: 'Copy diagram source' }))

    await waitFor(() => expect(writeText).toHaveBeenCalledWith(chart))
  })

  it('downloads the drawing as an SVG file named after its title', async () => {
    const createObjectURL = vi.fn((blob: Blob) => (void blob, 'blob:diagram'))
    Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() })
    const downloads: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
      downloads.push(this.download)
    })
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    show(<MermaidDiagram chart="graph TD; A-->B" title="Потеря сессии: два хранилища" />)
    await screen.findByTestId('mmd-render-1')

    fireEvent.click(screen.getByRole('button', { name: 'Download SVG' }))

    expect(downloads).toEqual(['потеря-сессии-два-хранилища.svg'])
    expect(createObjectURL.mock.calls[0][0].type).toBe('image/svg+xml')
  })

  it('opens full screen from its button and with Enter on the drawing, and closes with Escape', async () => {
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    show(<MermaidDiagram chart="graph TD; A-->B" title="Analysis queue" />)
    await screen.findByTestId('mmd-render-1')

    fireEvent.click(screen.getByRole('button', { name: 'Open full screen' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Analysis queue')).toBeInTheDocument()
    // The full-screen copy carries ids of its own, so its markers do not point into the inline one.
    expect(dialog.querySelector('#mmd-render-1-full')).not.toBeNull()
    expect(dialog.querySelector('[id="mmd-render-1_arrow"]')).toBeNull()

    fireEvent.keyDown(dialog, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    fireEvent.keyDown(screen.getByRole('button', { name: 'Open the diagram full screen' }), { key: 'Enter' })
    expect(await screen.findByRole('dialog')).toBeInTheDocument()
  })

  it('gives focus back to what opened it when full screen closes', async () => {
    // Radix hands focus back to a Dialog.Trigger, and this viewer has none — it opens from the
    // drawing or from the toolbar — so without its own return focus fell to the top of the page.
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')

    for (const name of ['Open the diagram full screen', 'Open full screen']) {
      const opener = screen.getByRole('button', { name })
      act(() => opener.focus())
      if (name === 'Open full screen') fireEvent.click(opener)
      else fireEvent.keyDown(opener, { key: 'Enter' })
      const dialog = await screen.findByRole('dialog')
      expect(viewport(dialog)).toHaveFocus()

      fireEvent.keyDown(dialog, { key: 'Escape' })
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
      expect(opener).toHaveFocus()
    }
  })

  it('zooms with its buttons and keys in full screen', async () => {
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')
    fireEvent.click(screen.getByRole('button', { name: 'Open full screen' }))
    const dialog = await screen.findByRole('dialog')
    const zoom = () => within(dialog).getByRole('button', { name: 'Actual size' })

    expect(zoom()).toHaveTextContent('100%')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Zoom in' }))
    expect(zoom()).toHaveTextContent('125%')
    fireEvent.keyDown(dialog, { key: '-' })
    expect(zoom()).toHaveTextContent('100%')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Zoom out' }))
    expect(zoom()).toHaveTextContent('80%')
    fireEvent.click(zoom())
    expect(zoom()).toHaveTextContent('100%')
  })

  // The viewer is drawn inside a dialog portal, and a portal mounts its content one render
  // AFTER the component that owns it. Everything below is what an effect reading the viewport
  // ref on mount silently lost (measured in Chrome 2026-09-28: no fit, no wheel zoom).

  it('opens full screen with the whole drawing fitted to the screen', async () => {
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(1000)
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(800)
    renderDiagram.mockResolvedValue(drawing('mmd-render-1', '', 2000, 1000))
    show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')

    fireEvent.click(screen.getByRole('button', { name: 'Open full screen' }))
    const dialog = await screen.findByRole('dialog')

    // min((1000 - 2·32) / 2000, (800 - 2·32) / 1000) = 0.468
    expect(zoomLabel(dialog)).toHaveTextContent('47%')
  })

  it('fits the drawing once the full-screen area gets its size, if it had none when it opened', async () => {
    vi.stubGlobal('ResizeObserver', ReportingResizeObserver)
    renderDiagram.mockResolvedValue(drawing('mmd-render-1', '', 2000, 1000))
    show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')
    fireEvent.click(screen.getByRole('button', { name: 'Open full screen' }))
    const dialog = await screen.findByRole('dialog')
    expect(zoomLabel(dialog)).toHaveTextContent('100%')

    expect(ReportingResizeObserver.report(viewport(dialog), 1000, 800)).toBe(true)

    expect(zoomLabel(dialog)).toHaveTextContent('47%')
  })

  it('zooms toward the cursor with the wheel, without scrolling the page behind', async () => {
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')
    fireEvent.click(screen.getByRole('button', { name: 'Open full screen' }))
    const dialog = await screen.findByRole('dialog')
    const area = viewport(dialog)
    const drawn = area.firstElementChild as HTMLElement
    expect(drawn.style.transform).toBe('translate(0px, 0px) scale(1)')

    // Neither Ctrl (which the dialog's scroll lock lets through for pinch zoom) nor a plain wheel
    // may reach the page: only this viewer's own listener can take them.
    const wheel = new WheelEvent('wheel', { deltaY: -100, ctrlKey: true, clientX: 100, clientY: 50, bubbles: true, cancelable: true })
    act(() => void area.dispatchEvent(wheel))

    expect(wheel.defaultPrevented).toBe(true)
    // Ctrl+wheel is a trackpad pinch: factor e^(100·0.01) = 2.718, about the cursor (100, 50).
    const [x, y, scale] = drawn.style.transform.match(/-?[\d.]+/g)!.map(Number)
    expect(scale).toBeCloseTo(Math.E, 3)
    expect((100 - x) / scale).toBeCloseTo(100, 3)
    expect((50 - y) / scale).toBeCloseTo(50, 3)
    expect(zoomLabel(dialog)).toHaveTextContent('272%')
  })

  it('says by how much a drawing wider than its column was shrunk, and keeps its tools in view', async () => {
    vi.stubGlobal('ResizeObserver', ReportingResizeObserver)
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    const { container } = show(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')

    const body = container.querySelector('figure > div') as HTMLElement
    expect(ReportingResizeObserver.report(body, 200, 300)).toBe(true)

    expect(screen.getByTitle('Shown smaller to fit the column')).toHaveTextContent('50%')
  })

  it('measures its column even when the drawing appears after the component did', async () => {
    // A chat block can arrive empty, or first fail to parse and then be finished: either way the
    // figure's body is attached later than the component mounts.
    vi.stubGlobal('ResizeObserver', ReportingResizeObserver)
    renderDiagram.mockResolvedValue(drawing('mmd-render-1'))
    const { container, rerender } = show(<MermaidDiagram chart="   " />)
    rerender(<MermaidDiagram chart="graph TD; A-->B" />)
    await screen.findByTestId('mmd-render-1')

    const body = container.querySelector('figure > div') as HTMLElement
    expect(ReportingResizeObserver.report(body, 200, 300)).toBe(true)

    expect(screen.getByTitle('Shown smaller to fit the column')).toHaveTextContent('50%')
  })
})
