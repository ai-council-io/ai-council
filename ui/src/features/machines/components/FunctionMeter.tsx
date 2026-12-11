import { cn } from '@/lib/utils'
import type { HookMachineFunction } from '../api/use-machines'

/**
 * Council's functions in one agent as a row of segments, one per function, in the program's order:
 * filled where it works, half where it works partly, hollow where the agent has no way for it,
 * dashed where Council has not worked it out or no live session has run it. Read with the count
 * beside it; the colour is never the only carrier.
 */
const SEGMENT: Record<string, string> = {
  works: 'bg-emerald-500/80 border-emerald-500/80',
  partly: 'border-emerald-500/80 bg-[linear-gradient(90deg,var(--color-emerald-500)_50%,transparent_50%)]',
  absent: 'border-muted-foreground/60',
  'not-yet': 'border-dashed border-muted-foreground/70',
  unchecked: 'border-dashed border-amber-500/80',
}

export function FunctionMeter({ functions }: { functions: HookMachineFunction[] }) {
  return (
    <span aria-hidden="true" className="inline-flex shrink-0 gap-[3px]">
      {functions.map((fn) => (
        <span
          key={fn.id}
          data-state={fn.state}
          className={cn('h-2.5 w-2 rounded-[2px] border', SEGMENT[fn.state] ?? SEGMENT.absent)}
        />
      ))}
    </span>
  )
}
