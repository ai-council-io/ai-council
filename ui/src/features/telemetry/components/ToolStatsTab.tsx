import { useState } from 'react'
import { ALL_RUNS, type RunGroup } from '../lib/run-kinds'
import { CheckpointDeliveryPanel } from './CheckpointDeliveryPanel'
import { ResponseQualityPanel } from './ResponseQualityPanel'
import { RunKindFilter } from './RunKindFilter'
import { ToolUsagePanel } from './ToolUsagePanel'
import { TopToolsPanel } from './TopToolsPanel'

/**
 * MCP Live → Tool Stats.
 *
 * The run filter governs exactly the two panels drawn inside its rule: adoption and answer
 * quality, both read from `/telemetry/tool-usage`. Active sessions and checkpoint delivery come
 * from other reads that carry no kind of run, so they sit outside it — the rule is how the page
 * says which numbers the chip changed, without a sentence on every card.
 *
 * Before the filter, one population mixed people with background jobs: on 2026-10-21, 59 % of a
 * month's calls were ticket distillation, so "list_knowledge found nothing 56 %" described the
 * distiller (87 %) rather than the people (11 %).
 */
export function ToolStatsTab() {
  const [group, setGroup] = useState<RunGroup>(ALL_RUNS)

  return (
    <div className="space-y-4">
      <TopToolsPanel />
      <section
        aria-label="Calls by who ran them"
        className="space-y-4 border-l-2 border-primary/40 pl-3 sm:pl-4"
      >
        <RunKindFilter selected={group} onSelect={setGroup} />
        <ToolUsagePanel runGroup={group} onShowAll={() => setGroup(ALL_RUNS)} />
        {/* Adoption answers "is it called"; this answers "does the call come back with
            anything" — the read side of the result fingerprints (AM-2.1, AM-7.2). */}
        <ResponseQualityPanel runGroup={group} />
      </section>
      {/* Adoption and answer quality are about what an agent ASKED for. This one is about
          what the product PUSHED and whether it arrived — the other direction, and the one
          that used to live only in a log file on the developer's own machine. */}
      <CheckpointDeliveryPanel />
    </div>
  )
}
