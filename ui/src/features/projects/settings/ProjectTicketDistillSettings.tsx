import { useId, useState } from 'react'
import { Ticket } from 'lucide-react'
import { toast } from 'sonner'
import { GrantName } from '@/components/common/PermissionNote'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Switch } from '@/components/ui/switch'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { Notice } from '@/features/review/components/Notice'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import {
  useSaveTicketDistillSettings,
  useTicketDistillSettings,
  type TicketDistillChange,
  type TicketDistillSettings,
} from './api/use-ticket-distill-settings'
import { useProjectSettingsContext } from './use-settings-context'
import { readBudget, type WorkUnit } from './work-budget'
import { DailyBudgetField, WorkQueueLine } from './work-controls'

/** Settings > Ticket distillation: the route element. */
export default function ProjectTicketDistillSettings() {
  const { project } = useProjectSettingsContext()
  return <TicketDistillSettingsSection project={project} />
}

const TICKETS: WorkUnit = { one: 'ticket', many: 'tickets' }

function storedKey(stored: TicketDistillSettings): string {
  return [stored.model, stored.enabled, stored.daily_budget].join('|')
}

/**
 * How this project's tickets become knowledge (KC-2.18): whether at all, by which model, how many a
 * day, and what waits. The choices and the queue are review-service's; the ticket sweep asks before
 * it hands any ticket to the agent, so a change applies to the next sweep.
 *
 * It answers to `Tickets · Edit`: who may change the project's tickets decides how they are
 * distilled.
 */
export function TicketDistillSettingsSection({
  project,
}: Readonly<{ project: Pick<Project, 'id' | 'owner_id'> }>) {
  const canOnProject = useCanOnProject()
  const mayChange = canOnProject(project, 'tickets', 'edit')
  const read = useTicketDistillSettings(project.id)

  let body
  if (read.isPending) {
    body = <p className="text-sm text-muted-foreground">Reading the ticket distillation settings…</p>
  } else if (read.isError) {
    body = (
      <p className="text-sm text-destructive">
        {extractApiError(read.error, 'Could not read this project’s ticket distillation settings')}
      </p>
    )
  } else {
    body = (
      <TicketDistillForm
        key={storedKey(read.data)}
        projectId={project.id}
        stored={read.data}
        mayChange={mayChange}
      />
    )
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Ticket className="h-4 w-4" />
          Ticket distillation
        </CardTitle>
        <CardDescription>
          Whether this project’s tickets are turned into knowledge entries, by which model, and how
          many a day.
        </CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}

function TicketDistillForm({
  projectId,
  stored,
  mayChange,
}: Readonly<{ projectId: string; stored: TicketDistillSettings; mayChange: boolean }>) {
  const modelLabel = useId()
  const switchLabel = useId()
  const budgetLabel = useId()
  const [enabled, setEnabled] = useState(stored.enabled)
  const [model, setModel] = useState(stored.model)
  const [budgetText, setBudgetText] = useState(
    stored.daily_budget === null ? '' : String(stored.daily_budget),
  )
  const [refusal, setRefusal] = useState('')
  const save = useSaveTicketDistillSettings(projectId)

  const storedOffered = stored.models.some((m) => m.id === stored.model)
  const offered = stored.models.some((m) => m.id === model)
  const locked = !mayChange || save.isPending
  const budget = readBudget(budgetText, TICKETS)
  const defaultModel = stored.models.find((m) => m.is_default)

  const change: TicketDistillChange = {}
  if (enabled !== stored.enabled) change.enabled = enabled
  if (model !== stored.model) change.model = model
  if (!budget.problem && budget.value !== stored.daily_budget) change.daily_budget = budget.value ?? 0
  const savable = Object.keys(change).length > 0 && !budget.problem && (change.model === undefined || offered)

  const edited = (apply: () => void) => {
    setRefusal('')
    apply()
  }

  const submit = () => {
    setRefusal('')
    save.mutate(change, {
      onSuccess: () => toast.success('Ticket distillation saved. The next ticket sweep uses it.'),
      onError: (err) => setRefusal(extractApiError(err, 'Could not save the ticket distillation settings')),
    })
  }

  return (
    <div className="space-y-6">
      {stored.unusable_reason && (
        <Notice tone="caution">
          <p className="font-medium">No ticket of this project is distilled until this is changed.</p>
          <p className="text-muted-foreground">{stored.unusable_reason}</p>
        </Notice>
      )}

      <div className="space-y-2">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0 space-y-0.5">
            <p id={switchLabel} className="text-sm font-medium">
              Turn this project’s tickets into knowledge
            </p>
            <p className="text-xs leading-relaxed text-muted-foreground">
              Off, tickets are still read from the tracker and shown, and none is handed to the
              agent; they wait and are distilled once it is switched on.
            </p>
          </div>
          <Switch
            aria-labelledby={switchLabel}
            data-testid="ticket-distill-enabled"
            checked={enabled}
            onCheckedChange={(next) => edited(() => setEnabled(next))}
            disabled={locked}
            className="mt-0.5"
          />
        </div>
        <WorkQueueLine
          queue={stored.queue}
          enabled={stored.enabled}
          dailyBudget={stored.daily_budget}
          unit={TICKETS}
          waitsFor="distillation"
          handedTo="the agent"
        />
      </div>

      <div className="space-y-2">
        <p id={modelLabel} className="text-sm font-medium">
          Model
        </p>
        {!stored.chosen && defaultModel && (
          <p className="text-xs text-muted-foreground" data-testid="ticket-distill-default">
            This project has not chosen a model. Its tickets are distilled by{' '}
            <span className="text-foreground">{defaultModel.label}</span>, the first this
            installation offers.
          </p>
        )}
        {!storedOffered && (
          <div className="flex flex-wrap items-baseline gap-x-3 rounded-md border border-dashed px-3 py-2">
            <span className="font-mono text-xs">{stored.model}</span>
            <span className="text-xs text-muted-foreground">No longer offered — choose another</span>
          </div>
        )}
        <div role="radiogroup" aria-labelledby={modelLabel} className="grid gap-2 sm:grid-cols-2">
          {stored.models.map((option) => (
            <label
              key={option.id}
              data-testid={`ticket-distill-option-${option.id}`}
              className={cn(
                'flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2.5 transition-colors',
                'hover:bg-muted/30 has-[:checked]:border-foreground/40 has-[:checked]:bg-muted/40',
                'has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
                'has-[:disabled]:cursor-not-allowed has-[:disabled]:hover:bg-transparent',
              )}
            >
              <input
                type="radio"
                name={`ticket-distill-model-${projectId}`}
                value={option.id}
                checked={model === option.id}
                onChange={() => edited(() => setModel(option.id))}
                disabled={locked}
                className="mt-0.5 h-4 w-4 shrink-0 accent-foreground"
              />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-medium">{option.label}</span>
                <span className="block font-mono text-xs text-muted-foreground [overflow-wrap:anywhere]">
                  {option.id}
                </span>
              </span>
              {option.is_default && (
                <span className="shrink-0 text-xs text-muted-foreground">Default</span>
              )}
            </label>
          ))}
        </div>
      </div>

      <div className="max-w-sm">
        <DailyBudgetField
          id={budgetLabel}
          label="Tickets a day"
          testId="ticket-distill-daily-budget"
          value={budgetText}
          problem={budget.problem}
          resetsAt={stored.queue.resets_at}
          unit={TICKETS}
          disabled={locked}
          onChange={(value) => edited(() => setBudgetText(value))}
        />
      </div>

      {mayChange ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="outline" onClick={submit} disabled={!savable || save.isPending}>
            {save.isPending ? 'Saving…' : 'Save ticket distillation'}
          </Button>
          {refusal && (
            <p role="alert" className="text-sm text-destructive">
              {refusal}
            </p>
          )}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          Changing it needs <GrantName>{grantLabel('project_feature', 'tickets', 'edit')}</GrantName>.
        </p>
      )}
    </div>
  )
}
