import { RefreshCw } from 'lucide-react'
import type { ReactNode } from 'react'

import { Button } from '@/components/ui/button'
import { useSystemHealth } from '../api/use-system-health'
import { watchdogVerdict, type WatchdogVerdict } from '../lib/section-verdicts'
import { AgentImpedimentsSection } from './AgentImpedimentsSection'
import { AlertsBlindSpots, ClaudeCliBlindSpots, JobsBlindSpots, MachinesBlindSpots } from './BlindSpots'
import { ForgePreflightPanel } from './ForgePreflightPanel'
import { HealthTabs } from './HealthTabs'
import { HostProcessesSection } from './HostProcessesSection'
import { KnowledgeReviewSection } from './KnowledgeReviewSection'
import { MachinesSection } from './MachinesSection'
import { OrphanDataSection } from './OrphanDataSection'
import { ProjectArchivesSection } from './ProjectArchivesSection'
import { ResponseFidelitySection } from './ResponseFidelitySection'
import type { TabId } from '../lib/address'
import { useTabMarks } from './tab-marks'
import { VectorIndexSection } from './VectorIndexSection'
import { WatchdogPanel } from './WatchdogPanel'

// --------------------------------------------------------------------------- #
// System health: what the watchdog and the stack's own reports say, one area   #
// at a time.                                                                   #
//                                                                              #
// It was one page of nine sections and too long to read; it is six tabs now.   #
// A tab hides what is on it, so each tab says its own state while closed       #
// (`tab-marks.ts`), and the watchdog's ledger stays above the tabs. The open   #
// tab lives in the address.                                                    #
//                                                                              #
// Visual family: the operator manifest shared with Branch Sweeps, Developer    #
// VMs and Analysis Sources — mono micro-labels, hairline rules and verdict     #
// rails, a ledger strip in tabular numerals. Drift here reads as a different   #
// product.                                                                     #
// --------------------------------------------------------------------------- #

const VERDICT_WORDS: Record<WatchdogVerdict, string> = {
  quiet: '● quiet',
  alerting: '● alerting',
  unknown: '○ unknown',
}

const VERDICT_TONE: Record<WatchdogVerdict, string> = {
  quiet: 'text-emerald-500',
  alerting: 'text-destructive',
  unknown: 'text-amber-500',
}

/** A section's name, and which service's report it reads — what its verdict is worth depends on it. */
function SectionTitle({ label, source }: { label: string; source: string }) {
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
      <h2 className="text-xl font-semibold tracking-tight">{label}</h2>
      <span className="font-mono text-xs text-muted-foreground/70">{source}</span>
    </div>
  )
}

function Section({ label, source, children }: { label: string; source: string; children: ReactNode }) {
  return (
    <section className="space-y-5">
      <SectionTitle label={label} source={source} />
      {children}
    </section>
  )
}

function Ledger({ health }: { health: ReturnType<typeof useSystemHealth> }) {
  const { data, refetch, isFetching } = health
  const verdict = watchdogVerdict(data)
  return (
    <div className="flex flex-wrap items-baseline gap-x-6 gap-y-2 font-mono text-xs text-muted-foreground/70">
      <span>
        targets <span className="tabular-nums text-foreground">{data?.targets_up ?? '—'}</span>
        {' / '}
        <span className="tabular-nums">{data ? data.targets_up + data.targets_down : '—'}</span>
      </span>
      <span>
        alerts <span className="tabular-nums text-foreground">{data ? data.alerts.length : '—'}</span>
      </span>
      <span className={VERDICT_TONE[verdict]}>{VERDICT_WORDS[verdict]}</span>
      <Button
        variant="ghost" size="sm" onClick={() => void refetch()} disabled={isFetching}
        className="ml-auto h-6 px-2" aria-label="Ask the watchdog again"
      >
        <RefreshCw className={`h-3 w-3 ${isFetching ? 'animate-spin' : ''}`} />
      </Button>
    </div>
  )
}

function panels(health: ReturnType<typeof useSystemHealth>): Record<TabId, ReactNode> {
  const watched = health.data ? health.data.targets_up + health.data.targets_down : 0
  return {
    alerts: (
      <>
        <WatchdogPanel data={health.data} isError={health.isError} />
        <AlertsBlindSpots watched={watched} />
      </>
    ),
    'claude-cli': (
      <>
        <Section label="Host processes and the model" source="prometheus">
          <HostProcessesSection />
        </Section>
        <ClaudeCliBlindSpots />
      </>
    ),
    jobs: <JobsPanel />,
    'knowledge-review': (
      <Section label="Knowledge review" source="graph-service">
        <KnowledgeReviewSection />
      </Section>
    ),
    data: <DataPanel />,
    machines: <MachinesPanel />,
  }
}

/** Every computer Council's hooks were installed on, and what those reports cannot see. */
function MachinesPanel() {
  return (
    <>
      <Section label="Computers with AI Council's hooks" source="state-service">
        <MachinesSection />
      </Section>
      <MachinesBlindSpots />
    </>
  )
}

/** What the gateway's response models drop, and what unattended host jobs could not do. */
function JobsPanel() {
  return (
    <>
      <Section label="Response fidelity" source="api-gateway">
        <ResponseFidelitySection />
      </Section>
      <Section label="Agent impediments" source="host jobs">
        <AgentImpedimentsSection />
      </Section>
      <JobsBlindSpots />
    </>
  )
}

/** ADR-180 and ADR-191: state-service's reports, not Prometheus's — the watchdog cannot hide them. */
function DataPanel() {
  return (
    <>
      <Section label="Forge destinations" source="forge-service">
        <ForgePreflightPanel />
      </Section>
      <Section label="Project data left behind" source="state-service">
        <OrphanDataSection />
      </Section>
      <Section label="Deleted projects" source="state-service">
        <ProjectArchivesSection />
      </Section>
      <Section label="Vector index" source="state-service">
        <VectorIndexSection />
      </Section>
    </>
  )
}

export default function SystemHealthPage() {
  const health = useSystemHealth()
  const marks = useTabMarks(health)
  return (
    <div className="mx-auto max-w-4xl px-4 py-10 space-y-8 sm:px-6">
      <header className="space-y-4">
        <div className="font-mono text-xs text-muted-foreground/60">admin / system-health</div>
        <h1 className="text-4xl font-semibold tracking-tight">System health</h1>
        <p className="text-muted-foreground max-w-2xl leading-relaxed">
          What the alert rules and the stack&apos;s own reports say right now, one area at a time.
          A closed tab keeps its mark current, so nothing goes quiet because another tab is open.
        </p>
      </header>
      <Ledger health={health} />
      <HealthTabs marks={marks} panels={panels(health)} />
      <footer className="pt-6 border-t border-border/60 font-mono text-xs text-muted-foreground/50">
        ai council · prometheus alerts · admin-observability
      </footer>
    </div>
  )
}
