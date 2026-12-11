import type { ReactNode } from 'react'
import { useSearchParams } from 'react-router'

import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { cn } from '@/lib/utils'
import { isTab, TAB_IDS, TAB_PARAM, type TabId } from '../lib/address'
import type { TabMark, Tone } from './tab-marks'

/**
 * The tab strip of System health: six areas, one open at a time, each saying its state while
 * closed.
 *
 * The strip reads as a row of the page's own verdict rails — a hairline grid of cells, each with
 * the rail colour of its mark and the mark's words under the name — so an area that went bad is
 * visible from any other tab, in words as well as colour. The open tab lives in `?tab=` (view
 * state, not an entity: shareable, kept on reload, replaced rather than pushed, as on the Knowledge
 * review page); an address naming no tab opens Alerts.
 */

const LABEL: Record<TabId, string> = {
  alerts: 'Alerts',
  'claude-cli': 'Claude CLI',
  jobs: 'Gateway and jobs',
  'knowledge-review': 'Knowledge review',
  data: 'Data',
  machines: 'Machines',
}

const RAIL: Record<Tone, string> = {
  quiet: 'border-l-emerald-500/70',
  attention: 'border-l-destructive/70',
  unknown: 'border-l-amber-500/70',
}

const WORDS: Record<Tone, string> = {
  quiet: 'text-muted-foreground',
  attention: 'text-destructive',
  unknown: 'text-amber-600 dark:text-amber-500',
}

function useOpenTab(): [TabId, (next: string) => void] {
  const [params, setParams] = useSearchParams()
  const asked = params.get(TAB_PARAM)
  const show = (next: string) => {
    const merged = new URLSearchParams(params)
    merged.set(TAB_PARAM, next)
    setParams(merged, { replace: true })
  }
  return [isTab(asked) ? asked : 'alerts', show]
}

function Trigger({ id, mark }: { id: TabId; mark: TabMark }) {
  return (
    <TabsTrigger
      value={id}
      data-tab={id}
      data-tone={mark.tone}
      className={cn(
        'h-auto flex-col items-start justify-start gap-1 rounded-none border-l-2 bg-background px-3 py-2.5',
        'text-left whitespace-normal text-muted-foreground shadow-none hover:bg-muted/40',
        'data-[state=active]:bg-muted data-[state=active]:text-foreground data-[state=active]:shadow-none',
        RAIL[mark.tone],
      )}
    >
      <span className="text-sm font-medium tracking-tight">{LABEL[id]}</span>
      <span className={cn('font-mono text-xs tabular-nums', WORDS[mark.tone])}>{mark.words}</span>
    </TabsTrigger>
  )
}

export function HealthTabs({
  marks,
  panels,
}: {
  marks: Record<TabId, TabMark>
  panels: Record<TabId, ReactNode>
}) {
  const [open, show] = useOpenTab()
  return (
    <Tabs value={open} onValueChange={show}>
      {/* The hairlines are the list's background showing through the gaps, so an odd last
          cell on a phone spans the row instead of leaving a grey slot beside it, and every cell
          stretches to the row: a mark that wraps to two lines makes the row taller, and a
          centred cell would show the background above and below it as a grey frame. */}
      <TabsList
        aria-label="System health areas"
        className="grid h-auto w-full grid-cols-2 items-stretch gap-px rounded-none bg-border/60 p-0 sm:grid-cols-3 lg:grid-cols-6 [&>*:last-child:nth-child(odd)]:col-span-2 sm:[&>*:last-child:nth-child(odd)]:col-span-1"
      >
        {TAB_IDS.map((id) => (
          <Trigger key={id} id={id} mark={marks[id]} />
        ))}
      </TabsList>
      {TAB_IDS.map((id) => (
        <TabsContent key={id} value={id} className="mt-10 space-y-12">
          {panels[id]}
        </TabsContent>
      ))}
    </Tabs>
  )
}
