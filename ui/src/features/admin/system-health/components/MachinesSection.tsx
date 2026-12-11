import { CircleSlash } from 'lucide-react'

import { useEveryMachine, type HookMachine } from '@/features/machines/api/use-machines'
import { MachineList } from '@/features/machines/components/MachineList'

/**
 * Every computer Council's hooks were installed on, as it last reported itself (HK-7.4, HK-D11):
 * those that do not fully work first, each named by its owner — the person whose key installed it.
 * The ledger counts what the rows show; a report that could not be read says nothing about the
 * computers, not that they are fine.
 */
export function MachinesSection() {
  const { data, isLoading, isError } = useEveryMachine()

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Reading what the computers reported…</p>
  }
  if (isError || !data) return <ReportsUnread />

  return (
    <div className="space-y-4">
      {data.machines.length > 0 && <MachinesLedger machines={data.machines} />}
      <MachineList machines={data.machines} showOwner />
    </div>
  )
}

function ReportsUnread() {
  return (
    <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
      <div className="flex items-center gap-2 font-semibold tracking-tight">
        <CircleSlash className="h-4 w-4 text-amber-500" />
        The computers' reports could not be read
      </div>
      <p className="text-sm leading-relaxed text-muted-foreground">
        The gateway did not answer for this section, so it says nothing about the computers —
        not that every one of them works.
      </p>
    </div>
  )
}

function MachinesLedger({ machines }: { machines: HookMachine[] }) {
  const troubled = machines.filter((m) => !m.fully_working).length
  const silent = machines.filter((m) => m.silent).length
  return (
    <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1 font-mono text-xs text-muted-foreground/70">
      <span>
        computers <span className="tabular-nums text-foreground">{machines.length}</span>
      </span>
      <span className={troubled > 0 ? 'text-destructive' : undefined}>
        not fully working <span className="tabular-nums">{troubled}</span>
      </span>
      <span>
        not heard from <span className="tabular-nums">{silent}</span>
      </span>
    </div>
  )
}
