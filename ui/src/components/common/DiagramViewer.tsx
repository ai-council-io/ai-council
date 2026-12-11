import { useMemo, useState, type ReactNode } from 'react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { Check, Copy, Download, Minus, Plus, Scan, X } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Separator } from '@/components/ui/separator'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { forFullScreen, type RenderedDiagram } from '@/lib/diagram/engine'
import { downloadSvg } from '@/lib/diagram/files'
import { useCopySource } from '@/lib/diagram/use-copy-source'
import { usePanZoom } from '@/lib/diagram/use-pan-zoom'

/** A small icon button with its name as a tooltip — the one control shape diagrams use. */
export function DiagramAction({ label, onClick, children }: Readonly<{ label: string; onClick: () => void; children: ReactNode }>) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label={label}
          onClick={onClick}
          className="h-7 w-7 text-muted-foreground hover:text-foreground [&_svg]:size-3.5"
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}

interface DiagramViewerProps {
  drawing: RenderedDiagram
  /** The source as the author wrote it — what "Copy" hands back. */
  source: string
  title?: string
  onClose: () => void
}

/**
 * A diagram on the whole screen, to be read at any size: drag to move, scroll or +/− to zoom,
 * 0 to fit, 1 for actual size, arrows to pan. Opens fitted to the screen, never larger than
 * actual size.
 */
export function DiagramViewer({ drawing, source, title, onClose }: Readonly<DiagramViewerProps>) {
  const svg = useMemo(() => forFullScreen(drawing.svg, drawing.id), [drawing])
  const size = useMemo(() => ({ width: drawing.width, height: drawing.height }), [drawing.width, drawing.height])
  const { view, viewportRef, viewport, zoomIn, zoomOut, actualSize, fit, onKeyDown, viewportHandlers } = usePanZoom(size)
  const [copied, copy] = useCopySource(source)
  // What held focus when the viewer opened — the drawing or its toolbar button. Radix returns
  // focus only to a Dialog.Trigger, and this viewer has none, so without this a keyboard user
  // closing it would land at the top of the page.
  const [opener] = useState(() => document.activeElement)

  return (
    <DialogPrimitive.Root open onOpenChange={(open) => !open && onClose()}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/40 data-[state=open]:animate-in data-[state=open]:fade-in-0" />
        <DialogPrimitive.Content
          className="fixed inset-0 z-50 flex flex-col bg-background outline-none data-[state=open]:animate-in data-[state=open]:fade-in-0"
          onKeyDown={onKeyDown}
          // Focus goes to the drawing, not to the first button: a focused button opens its
          // tooltip, and the first Escape would then close the tooltip instead of the viewer.
          onOpenAutoFocus={(event) => {
            event.preventDefault()
            viewport.current?.focus()
          }}
          onCloseAutoFocus={(event) => {
            event.preventDefault()
            if (opener instanceof HTMLElement && opener.isConnected) opener.focus()
          }}
        >
          <div className="flex h-12 shrink-0 items-center gap-3 border-b px-4">
            <DialogPrimitive.Title className="min-w-0 flex-1 truncate text-sm font-medium">
              {title || 'Diagram'}
            </DialogPrimitive.Title>
            <DialogPrimitive.Description className="sr-only">
              Drag to move the diagram. Scroll, or press plus and minus, to zoom; 0 fits it to the screen and 1
              shows it at actual size.
            </DialogPrimitive.Description>
            <div className="flex shrink-0 items-center gap-0.5">
              <DiagramAction label="Zoom out" onClick={zoomOut}>
                <Minus />
              </DiagramAction>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-label="Actual size"
                onClick={actualSize}
                className="h-7 w-14 px-0 text-xs tabular-nums text-muted-foreground hover:text-foreground"
              >
                {Math.round(view.scale * 100)}%
              </Button>
              <DiagramAction label="Zoom in" onClick={zoomIn}>
                <Plus />
              </DiagramAction>
              <DiagramAction label="Fit to screen" onClick={fit}>
                <Scan />
              </DiagramAction>
              <Separator orientation="vertical" className="mx-1.5 h-5" />
              <DiagramAction label="Copy diagram source" onClick={copy}>
                {copied ? <Check /> : <Copy />}
              </DiagramAction>
              <DiagramAction label="Download SVG" onClick={() => downloadSvg(drawing, title)}>
                <Download />
              </DiagramAction>
              <DiagramAction label="Close" onClick={onClose}>
                <X />
              </DiagramAction>
            </div>
          </div>
          <div
            ref={viewportRef}
            tabIndex={0}
            aria-label="Diagram — drag to move, plus and minus to zoom"
            className="relative min-h-0 flex-1 cursor-grab touch-none select-none overflow-hidden outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring/50 active:cursor-grabbing"
            {...viewportHandlers}
          >
            <div
              className="absolute left-0 top-0 origin-top-left [&>svg]:block [&>svg]:h-auto [&>svg]:w-full [&>svg]:max-w-none"
              style={{ width: drawing.width, transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}
              dangerouslySetInnerHTML={{ __html: svg }}
            />
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}
