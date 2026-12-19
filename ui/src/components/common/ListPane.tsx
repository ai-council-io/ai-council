import type { ReactNode, Ref } from 'react'
import { ScrollArea } from '@/components/ui/scroll-area'
import { cn } from '@/lib/utils'

interface ListPaneProps {
  label: string
  viewportRef: Ref<HTMLDivElement>
  busy?: boolean
  summary?: ReactNode
  children: ReactNode
  testId?: string
}

export function ListPane({ label, viewportRef, busy, summary, children, testId }: ListPaneProps) {
  return (
    <ScrollArea
      type="auto"
      role="region"
      aria-label={label}
      aria-busy={busy || undefined}
      data-testid={testId}
      viewportRef={viewportRef}
      className={cn('h-full min-h-0 min-w-0 transition-opacity', busy && 'opacity-60')}
    >
      {/* The 10px track overlays this 12px inset. The detail's 4px inset completes the 16px gap. */}
      <div className="p-1 pr-3">
        {summary && <div className="mb-3 empty:hidden">{summary}</div>}
        {children}
      </div>
    </ScrollArea>
  )
}
