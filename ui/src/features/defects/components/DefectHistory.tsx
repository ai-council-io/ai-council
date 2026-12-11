import type { ReactNode } from 'react'
import { Markdown } from '@/components/common/Markdown'
import { cn } from '@/lib/utils'
import type { StatusStep } from '../lib/defect-body'
import { statusPhrase } from '../lib/status-word'

/** The colour of a stop on the rail: where the defect went at that step. */
const STOP: Record<string, string> = {
  open: 'border-amber-500 bg-amber-500/15',
  'in-progress': 'border-sky-500 bg-sky-500/15',
  fixed: 'border-emerald-500 bg-emerald-500/20',
  wontfix: 'border-zinc-400 bg-zinc-400/15',
  duplicate: 'border-zinc-400 bg-zinc-400/15',
}
const RECORDED = 'border-foreground/40 bg-background'

interface HistoryProps {
  /** The day the entry was written, `YYYY-MM-DD`, when the register knows it. */
  recorded: string | null
  steps: readonly StatusStep[]
  /** The change a person can make now — drawn as the rail's next stop. */
  next: ReactNode
}

/**
 * The life of a defect on one rail (DF-8.2): the day it was recorded, every dated status change with the note
 * and evidence written with it, and — as the next stop — the form that makes the following change, so the
 * person closing a defect reads what was claimed before writing what proves it.
 */
export function DefectHistory({ recorded, steps, next }: Readonly<HistoryProps>) {
  return (
    <div>
      <ol aria-label="History of the status" className="space-y-4">
        <Stop tone={RECORDED} date={recorded ?? 'date unknown'} title="Recorded" />
        {steps.map((s, i) => (
          <Stop key={`${s.date}-${i}`} tone={STOP[s.to] ?? RECORDED} date={s.date} title={`${statusPhrase(s.from)} → ${statusPhrase(s.to)}`}>
            {s.text && <Markdown content={s.text} className="prose-sm text-muted-foreground" />}
          </Stop>
        ))}
      </ol>
      <div className="relative mt-4 pl-7">
        <span aria-hidden className="absolute top-1 left-0 h-[13px] w-[13px] rounded-full border-2 border-dashed border-muted-foreground/60 bg-background" />
        {next}
      </div>
    </div>
  )
}

function Stop({ tone, date, title, children }: Readonly<{ tone: string; date: string; title: string; children?: ReactNode }>) {
  return (
    <li className="relative min-w-0 pl-7">
      {/* -bottom-4 equals the list's space-y-4 and the form's mt-4: the segment ends at the next dot. */}
      <span aria-hidden className="absolute top-4 -bottom-4 left-[6px] w-px bg-border" />
      <span aria-hidden className={cn('absolute top-1 left-0 h-[13px] w-[13px] rounded-full border-2', tone)} />
      <p className="flex flex-wrap items-baseline gap-x-2 text-sm">
        <span className="font-medium">{title}</span>
        <time className="text-xs tabular-nums text-muted-foreground">{date}</time>
      </p>
      {children && <div className="mt-1 min-w-0 wrap-anywhere">{children}</div>}
    </li>
  )
}
