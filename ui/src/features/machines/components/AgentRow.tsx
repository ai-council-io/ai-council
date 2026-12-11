import { useState } from 'react'
import { ChevronRight } from 'lucide-react'

import { cn } from '@/lib/utils'
import type { HookMachineAgent, HookMachineFunction } from '../api/use-machines'
import { NOT_WORKING, agentMeasure, hasHooks, whyNoHooks } from '../lib/standing'
import { FunctionMeter } from './FunctionMeter'

/**
 * One agent of a computer, for a person (HK-7.11): its name, what Council put in, and how many of
 * Council's functions work there — one line. What does not fully work opens on request, grouped by
 * why, in plain words; the hook program's technical reasons stay one more click away, never hidden
 * (HK invariant 11). An agent reported by an install older than the functions says so instead of
 * passing its old list off as today's.
 */

const LEVEL: Record<string, string> = { hooks: 'hooks', mcp: 'tools', skill: 'skill', rules: 'rules file' }

/**
 * Whether the row states a measure, so the levels it names belong beside it. A sentence already
 * says what works there ("only AI Council's tools work"); a raw "tools" after it reads as a stray
 * word, not as information.
 */
function measured(agent: HookMachineAgent): boolean {
  return hasHooks(agent) && agent.functions.length > 0
}

function Summary({ agent }: { agent: HookMachineAgent }) {
  if (!hasHooks(agent)) return <span className="text-muted-foreground">{whyNoHooks(agent)}</span>
  if (agent.functions.length === 0) {
    return <span className="text-muted-foreground">reported by an older install — details after it updates</span>
  }
  const measure = agentMeasure(agent.functions)
  return (
    <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-0.5">
      <FunctionMeter functions={agent.functions} />
      <span data-testid="agent-measure" className="tabular-nums">
        {measure.works} of {measure.total} functions work
      </span>
    </span>
  )
}

export function AgentRow({ agent }: { agent: HookMachineAgent }) {
  const [open, setOpen] = useState(false)
  const name = agent.name || agent.id
  const opens = detailsFor(agent).length > 0
  return (
    <li data-testid="machine-agent" className="min-w-0">
      <button
        type="button"
        disabled={!opens}
        aria-expanded={opens ? open : undefined}
        onClick={() => setOpen((was) => !was)}
        className="group grid w-full min-w-0 grid-cols-[1fr_auto] items-start gap-x-3 rounded-sm py-1 text-left text-sm focus-visible:outline-2 focus-visible:outline-ring sm:grid-cols-[11rem_1fr_auto]"
      >
        <span className="min-w-0 truncate font-medium text-foreground" title={name}>{name}</span>
        <span className="order-3 col-span-2 min-w-0 text-[13px] sm:order-none sm:col-span-1">
          <Summary agent={agent} />
          {measured(agent) && (
            <span data-testid="agent-levels" className="ml-2 font-mono text-[11px] text-muted-foreground/70">
              {agent.installed.map((level) => LEVEL[level] ?? level).join(' + ')}
            </span>
          )}
        </span>
        <ChevronRight aria-hidden="true"
          className={cn('h-4 w-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-90', !opens && 'invisible')}
        />
      </button>
      {open && <AgentDetails agent={agent} />}
    </li>
  )
}

function detailsFor(agent: HookMachineAgent): HookMachineFunction[] {
  return agent.functions.filter((fn) => fn.state !== 'works')
}

function AgentDetails({ agent }: { agent: HookMachineAgent }) {
  const name = agent.name || agent.id
  const lacking = detailsFor(agent)
  return (
    <div data-testid="agent-details" className="mb-3 ml-1 space-y-3 border-l border-border pl-4 pt-1 text-sm">
      {NOT_WORKING.map(({ state, heading, says }) => {
        const mine = lacking.filter((fn) => fn.state === state)
        if (mine.length === 0) return null
        return (
          <section key={state} className="space-y-1">
            <h4 className="font-medium text-foreground">{heading(name)}</h4>
            <p className="text-muted-foreground">{says(name)}</p>
            <ul className="space-y-0.5">
              {mine.map((fn) => <li key={fn.id}><span className="text-foreground">{fn.name}</span> — {fn.what}</li>)}
            </ul>
          </section>
        )
      })}
      <TechnicalDetails functions={lacking} />
    </div>
  )
}

function TechnicalDetails({ functions }: { functions: HookMachineFunction[] }) {
  const why = functions.flatMap((fn) => fn.why)
  if (why.length === 0) return null
  return (
    <details className="text-muted-foreground">
      <summary className="cursor-pointer select-none text-xs">Technical details</summary>
      <ul className="mt-1 space-y-1 break-words font-mono text-[11px] leading-relaxed">
        {why.map((line) => <li key={line}>{line}</li>)}
      </ul>
    </details>
  )
}
