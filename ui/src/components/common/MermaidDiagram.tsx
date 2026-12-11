import { useCallback, useEffect, useState, type KeyboardEvent } from 'react'
import { Check, Copy, Download, Loader2, Maximize2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useIsDark } from '@/lib/use-is-dark'
import { DiagramError, renderDiagram, type RenderedDiagram } from '@/lib/diagram/engine'
import { downloadSvg } from '@/lib/diagram/files'
import { useCopySource } from '@/lib/diagram/use-copy-source'
import { DiagramAction, DiagramViewer } from './DiagramViewer'

interface MermaidDiagramProps {
  chart: string
  className?: string
  /** Draw the figure's own frame. Off where the surrounding card already frames it. */
  framed?: boolean
  /** Names the diagram in the full-screen header and in the downloaded file. */
  title?: string
}

/** Below this share of its actual size a drawing says it was shrunk, and keeps its tools in view. */
const SHRUNK = 0.85

/**
 * The width of the element the returned callback ref is attached to, whenever it is attached.
 * A callback ref, because the figure's body is not there on every render: an empty chart or a
 * failure renders none, so an effect that read a ref object on mount would never measure the
 * body that appears once the drawing does.
 */
function useWidth(): [number | null, (element: HTMLElement | null) => (() => void) | undefined] {
  const [width, setWidth] = useState<number | null>(null)
  const measure = useCallback((element: HTMLElement | null) => {
    if (!element) return
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  return [width, measure]
}

/**
 * The drawing of `chart` in the app's current theme, drawn again when either changes. The previous
 * drawing stays up until the new one is ready, so a theme switch does not flash the placeholder.
 */
function useDrawing(chart: string): { drawing: RenderedDiagram | null; error: DiagramError | null } {
  const dark = useIsDark()
  const [drawing, setDrawing] = useState<RenderedDiagram | null>(null)
  const [error, setError] = useState<DiagramError | null>(null)

  useEffect(() => {
    const source = chart.trim()
    if (!source) return
    let cancelled = false
    renderDiagram(source, dark ? 'dark' : 'light').then(
      (drawn) => {
        if (cancelled) return
        setDrawing(drawn)
        setError(null)
      },
      (err: unknown) => {
        if (cancelled) return
        setDrawing(null)
        setError(err instanceof DiagramError ? err : new DiagramError('render', String(err)))
      },
    )
    return () => {
      cancelled = true
    }
  }, [chart, dark])

  return { drawing, error }
}

interface DiagramToolbarProps {
  drawing: RenderedDiagram
  source: string
  title?: string
  /** The share of its actual size the drawing is shown at. */
  scale: number
  onOpen: () => void
}

/**
 * The drawing's tools, on hover and on focus — and always while the drawing is shrunk, together
 * with by how much, because shrunk text is text nobody can read without them.
 */
function DiagramToolbar({ drawing, source, title, scale, onOpen }: Readonly<DiagramToolbarProps>) {
  const [copied, copy] = useCopySource(source)
  const shrunk = scale < SHRUNK
  return (
    <div
      className={cn(
        'absolute right-2 top-2 flex items-center gap-0.5 rounded-md border bg-background/90 p-0.5 shadow-sm backdrop-blur-sm transition-opacity',
        shrunk ? 'opacity-100' : 'opacity-0 group-hover/diagram:opacity-100 group-focus-within/diagram:opacity-100',
      )}
    >
      {shrunk && (
        <span className="px-1.5 text-[11px] tabular-nums text-muted-foreground" title="Shown smaller to fit the column">
          {Math.round(scale * 100)}%
        </span>
      )}
      <DiagramAction label="Copy diagram source" onClick={copy}>
        {copied ? <Check /> : <Copy />}
      </DiagramAction>
      <DiagramAction label="Download SVG" onClick={() => downloadSvg(drawing, title)}>
        <Download />
      </DiagramAction>
      <DiagramAction label="Open full screen" onClick={onOpen}>
        <Maximize2 />
      </DiagramAction>
    </div>
  )
}

/**
 * A mermaid diagram in the app's own style (ADR-176), drawn by `lib/diagram/engine`.
 *
 * Inline it is shown at actual size, or shrunk to fit its column — then its tools say by how much
 * and keep "Open full screen" in view. Clicking the drawing, Enter or Space opens it full screen.
 */
export function MermaidDiagram({ chart, className, framed = true, title }: Readonly<MermaidDiagramProps>) {
  const { drawing, error } = useDrawing(chart)
  const [open, setOpen] = useState(false)
  const [width, bodyRef] = useWidth()

  if (!chart.trim()) return null
  if (error) return <DiagramFailure error={error} chart={chart} className={className} />

  const scale = drawing && width && drawing.width > 0 ? Math.min(1, width / drawing.width) : 1
  const openOnKey = (event: KeyboardEvent) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    event.preventDefault()
    setOpen(true)
  }

  return (
    <figure className={cn('not-prose group/diagram relative m-0 min-w-0', framed && 'rounded-lg border bg-card', className)}>
      <div ref={bodyRef} className={cn('min-w-0', framed && 'p-4')}>
        {drawing ? (
          <div
            role="button"
            tabIndex={0}
            aria-label="Open the diagram full screen"
            onClick={() => setOpen(true)}
            onKeyDown={openOnKey}
            className="cursor-zoom-in rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring [&>svg]:mx-auto [&>svg]:block [&>svg]:h-auto"
            dangerouslySetInnerHTML={{ __html: drawing.svg }}
          />
        ) : (
          // Says what it is waiting for: an empty block read as "this diagram is blank" for the
          // half second the engine took to arrive (ADR-203).
          <div
            role="status"
            className="flex h-40 items-center justify-center gap-2 rounded-md bg-muted/60 text-sm text-muted-foreground"
          >
            <Loader2 className="h-4 w-4 shrink-0 animate-spin motion-reduce:animate-none" aria-hidden />
            Drawing diagram…
          </div>
        )}
      </div>
      {drawing && <DiagramToolbar drawing={drawing} source={chart} title={title} scale={scale} onOpen={() => setOpen(true)} />}
      {drawing && open && <DiagramViewer drawing={drawing} source={chart} title={title} onClose={() => setOpen(false)} />}
    </figure>
  )
}

/**
 * Why a diagram is not drawn, with the source beneath so it stays readable. The three causes are
 * kept apart because they have different owners: a renderer that never arrived needs a reload,
 * a text that does not parse needs its author, and a text that parses but cannot be drawn is
 * mermaid's to fix.
 */
function DiagramFailure({ error, chart, className }: Readonly<{ error: DiagramError; chart: string; className?: string }>) {
  const source = (
    <pre className="overflow-x-auto whitespace-pre-wrap font-mono text-xs text-muted-foreground">{chart}</pre>
  )
  if (error.kind === 'load') {
    return (
      <div className={cn('not-prose rounded-lg border bg-muted/40 p-3', className)}>
        <p className="mb-1 text-xs font-medium text-foreground">The diagram renderer did not load</p>
        <p className="mb-3 text-xs text-muted-foreground">
          Reload the page — a new version of the app may have been deployed. {error.message}
        </p>
        {source}
      </div>
    )
  }
  // mermaid's own message names the line, the column and the token it choked on; dropping it
  // left the reader with a red box and no way to tell which of forty lines was wrong.
  return (
    <div className={cn('not-prose rounded-lg border border-destructive/30 bg-destructive/5 p-3', className)}>
      <p className="mb-2 text-xs font-medium text-destructive">
        {error.kind === 'parse' ? 'Mermaid parse error' : 'The diagram could not be drawn'}
      </p>
      <pre className="mb-3 overflow-x-auto whitespace-pre-wrap rounded bg-destructive/10 p-2 font-mono text-xs text-destructive">
        {error.message.replace(/^Error:\s*/, '')}
      </pre>
      {source}
    </div>
  )
}
