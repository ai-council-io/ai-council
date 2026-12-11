import { useId, useState } from 'react'
import { CalendarClock } from 'lucide-react'
import { toast } from 'sonner'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Switch } from '@/components/ui/switch'
import { useUpdateProjectSettings } from '@/features/projects/api/use-update-project-settings'
import { scheduledAnalysisOn } from '@/features/projects/lib/scheduled-analysis'
import { extractApiError } from '@/lib/api-errors'
import type { Project } from '@/types/api'
import { findSection } from './sections'
import { useProjectSettingsContext } from './use-settings-context'

/** Settings > Scheduled analysis: the route element. */
export default function ProjectScheduledAnalysisSettings() {
  const { project, canManage } = useProjectSettingsContext()
  return <ScheduledAnalysisSection project={project} mayChange={canManage} />
}

/**
 * The switch's state: what the row stores, what the person just asked for while the server takes
 * it, and the server's sentence when it refused (the stored state then shows again).
 */
function useScheduledAnalysisSwitch(project: Pick<Project, 'id' | 'settings'>) {
  const stored = scheduledAnalysisOn(project.settings)
  const [asked, setAsked] = useState<boolean | null>(null)
  const [refusal, setRefusal] = useState('')
  const save = useUpdateProjectSettings(project.id)

  const change = (next: boolean) => {
    setRefusal('')
    setAsked(next)
    save.mutate(
      { scheduled_analysis: { enabled: next } },
      {
        onSuccess: () => {
          setAsked(null)
          toast.success(next ? 'Scheduled analysis switched on.' : 'Scheduled analysis switched off.')
        },
        onError: (err) => {
          setAsked(null)
          setRefusal(extractApiError(err, 'Could not change scheduled analysis'))
        },
      },
    )
  }
  return { stored, on: asked ?? stored, change, refusal, saving: save.isPending }
}

/**
 * The nightly full analysis, the hourly branch sweep and the commit poll — which re-analyses a
 * project when its default branch moves on the forge — rewrite every project without anybody
 * asking. A project kept as a frozen reference — the original a benchmark copies before every
 * measurement — is switched off here, and this is where an administrator reads why a project is
 * not being analysed.
 */
export function ScheduledAnalysisSection({
  project,
  mayChange,
}: Readonly<{ project: Pick<Project, 'id' | 'settings'>; mayChange: boolean }>) {
  const state = useScheduledAnalysisSwitch(project)
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <CalendarClock className="h-4 w-4" />
          Scheduled analysis
        </CardTitle>
        {/* One sentence for the card and the sub-nav tooltip: the registry's, so they cannot drift. */}
        <CardDescription>{findSection('scheduled-analysis')?.description}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <SwitchRow on={state.on} disabled={!mayChange || state.saving} onChange={state.change} />
        {!state.stored && <PausedNote />}
        {state.refusal && (
          <p role="alert" className="text-sm text-destructive">
            {state.refusal}
          </p>
        )}
      </CardContent>
    </Card>
  )
}

function SwitchRow({
  on,
  disabled,
  onChange,
}: Readonly<{ on: boolean; disabled: boolean; onChange: (next: boolean) => void }>) {
  const switchLabel = useId()
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0 space-y-0.5">
        <p id={switchLabel} className="text-sm font-medium">
          Analyse this project on a schedule
        </p>
        <p className="text-xs leading-relaxed text-muted-foreground">
          Off, the nightly full analysis, the re-analysis on a push to the default branch and
          the hourly branch sweep leave this project as it is: its graph, knowledge links and
          vectors stay exactly as they are now.
        </p>
      </div>
      <Switch
        aria-labelledby={switchLabel}
        checked={on}
        onCheckedChange={onChange}
        disabled={disabled}
        className="mt-0.5 shrink-0"
      />
    </div>
  )
}

function PausedNote() {
  return (
    <div className="space-y-1 rounded-md border border-dashed px-3 py-2 text-sm">
      <p className="font-medium">Paused — the scheduled passes skip this project.</p>
      <p className="text-xs text-muted-foreground">
        Each pass names it among the projects it left alone. Analyze on the project page still
        runs, and so does the re-analysis of a file an agent edits. Pushes that land meanwhile are
        analysed once it is switched back on.
      </p>
    </div>
  )
}
