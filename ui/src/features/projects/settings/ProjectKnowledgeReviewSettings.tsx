import { useId, useState, type ReactNode } from 'react'
import { BookCheck } from 'lucide-react'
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
import { QueueDiagnostics } from '@/features/knowledge-review/components/QueueDiagnostics'
import {
  secondOpinionVerdict,
  type SecondOpinionVerdict,
} from '@/features/knowledge-review/lib/second-opinion'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { Notice } from '@/features/review/components/Notice'
import { extractApiError } from '@/lib/api-errors'
import { formatRelativeTime } from '@/lib/format-date'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import {
  useKnowledgeReviewSettings,
  useSaveKnowledgeReviewSettings,
  type KnowledgeReviewChange,
  type KnowledgeReviewModelOption,
  type KnowledgeReviewSettings,
} from './api/use-knowledge-review-settings'
import { useProjectSettingsContext } from './use-settings-context'
import { readBudget, type WorkUnit } from './work-budget'
import { DailyBudgetField, WorkQueueLine } from './work-controls'

/** Settings > Knowledge review: the route element. */
export default function ProjectKnowledgeReviewSettings() {
  const { project } = useProjectSettingsContext()
  return <KnowledgeReviewSettingsSection project={project} />
}

/** A form starts over from every stored state a save answers with. */
function storedKey(stored: KnowledgeReviewSettings): string {
  return [
    stored.model, stored.enabled, stored.second_opinion, stored.daily_budget, stored.budget_source,
  ].join('|')
}

/**
 * How this project's knowledge entries are checked against its code (R-KR-38, KC-2.18): whether at
 * all, by which model — each offered model beside how it measured on the project's own known-answer
 * set (R-KR-39) — with which second opinion and how many entries a day, and what waits.
 *
 * The choices, the default, the measurements and the queue are review-service's: the page draws
 * what the server answers and holds no list of its own. A project that chose nothing is reviewed by
 * the model that measured best here — so the page says which model that is, and why.
 *
 * It answers to `Code Review · Edit`, like the code reviewer: every setting here decides how much
 * model time the project's knowledge spends.
 */
export function KnowledgeReviewSettingsSection({
  project,
}: Readonly<{ project: Pick<Project, 'id' | 'owner_id'> }>) {
  const canOnProject = useCanOnProject()
  const mayChange = canOnProject(project, 'review', 'edit')
  const read = useKnowledgeReviewSettings(project.id)

  let body
  if (read.isPending) {
    body = <p className="text-sm text-muted-foreground">Reading the knowledge review settings…</p>
  } else if (read.isError) {
    // Never an empty form: nothing selected reads as "no reviewer", and a Save from it would
    // overwrite a choice the page never saw.
    body = (
      <p className="text-sm text-destructive">
        {extractApiError(read.error, 'Could not read this project’s knowledge review settings')}
      </p>
    )
  } else {
    body = (
      <KnowledgeReviewForm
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
          <BookCheck className="h-4 w-4" />
          Knowledge review
        </CardTitle>
        <CardDescription>
          Whether this project’s knowledge entries are checked against its code, by which model,
          and how many a day.
        </CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}

const ENTRIES: WorkUnit = { one: 'entry', many: 'entries' }

function KnowledgeQueue({ stored }: Readonly<{ stored: KnowledgeReviewSettings }>) {
  const { queue, enabled, daily_budget } = stored
  if (queue.diagnostics) {
    return <QueueDiagnostics report={queue.diagnostics} controls={{ enabled, daily_budget }} />
  }
  return (
    <>
      <WorkQueueLine queue={queue} enabled={enabled} dailyBudget={daily_budget}
        isDefault={stored.budget_source === 'default'} unit={ENTRIES} waitsFor="review" handedTo="the reviewer" />
      <p className="text-xs text-muted-foreground">Queue diagnostics — {queue.unknown_reason || 'the graph sent no observation'}.</p>
    </>
  )
}

/**
 * Why the default reviewer is the default, as review-service decided it (R-KR-39, KR-33): the best of
 * the models measured on the prompt the reviewer answers with now, or the installation's first. The
 * ranking itself — a precision bound — stays on the server: the page has no decision it informs.
 */
function defaultReason(stored: KnowledgeReviewSettings): string {
  if (stored.default_because === 'measured') {
    return stored.default_among > 1
      ? `the best of ${stored.default_among} models measured on this prompt`
      : 'the only model measured on this prompt'
  }
  return stored.models.some((m) => m.measured)
    ? 'the first this installation offers, since nothing measured here ranks one model above another'
    : 'the first this installation offers, since no model is measured here yet'
}

/** Whether and when a model was measured on this prompt — and, for the default, why it is the default. */
function HowMeasured({
  option,
  stored,
}: Readonly<{ option: KnowledgeReviewModelOption; stored: KnowledgeReviewSettings }>) {
  const when = option.measured_at ? `, ${formatRelativeTime(option.measured_at)}` : ''
  const facts = `(${option.probes} probes${when})`
  if (option.is_default && stored.default_because === 'measured') {
    const reason = defaultReason(stored)
    return <>{`${reason.charAt(0).toUpperCase()}${reason.slice(1)} ${facts}.`}</>
  }
  if (option.is_default) {
    return option.measured ? (
      <>Measured on this prompt {facts}, on nothing that ranks it; it is the first this installation offers.</>
    ) : (
      <>Not measured on this project yet, so it is the first this installation offers.</>
    )
  }
  return option.measured ? <>Measured on this prompt {facts}.</> : <>Not measured on this project yet.</>
}

/** The rule's threshold, in the words panel 07 says it with (R-KR-51). */
const SECOND_OPINION_READS: Record<'needed' | 'not-needed', string> = {
  needed: 'More than five wrong marks in a hundred, so a second opinion is needed.',
  'not-needed': 'Five or fewer wrong marks in a hundred, so a second opinion is not needed.',
}

/**
 * What the measurement of the chosen reviewer says about the second opinion — the one knob on this page
 * with a measured answer (R-KR-51, KR-33). Read off the same measurement, by the same function, as
 * panel 07; null is never «not needed».
 */
function SecondOpinionMeasured({
  option,
  model,
}: Readonly<{ option: KnowledgeReviewModelOption | undefined; model: string }>) {
  const label = option?.label ?? model
  if (!option || !option.measured) {
    return <Verdict verdict="unmeasured">Not measured yet: no finished set judges {label} on this prompt.</Verdict>
  }
  const verdict = secondOpinionVerdict(option)
  if (verdict === 'not-judged') {
    return <Verdict verdict={verdict}>Not judged on this base: {option.code_task_not_judged}.</Verdict>
  }
  if (verdict === 'unmeasured') {
    return (
      <Verdict verdict={verdict}>
        Not measured yet: {label} answered {option.fixture_holds} statements the code proves, fewer than
        the 30 a verdict needs.
      </Verdict>
    )
  }
  return (
    <Verdict verdict={verdict}>
      <JudgedCounts option={option} label={label} />{' '}
      <span className="text-foreground">{SECOND_OPINION_READS[verdict]}</span>
    </Verdict>
  )
}

/** The counts R-KR-51 was judged by: wrong marks on what the code proves, and the control. */
function JudgedCounts({ option, label }: Readonly<{ option: KnowledgeReviewModelOption; label: string }>) {
  return (
    <>
      Measured on this base: {label} marked {option.fixture_wrong} of {option.fixture_holds} statements
      the code proves true, and {option.fixture_outdated_marked} of {option.fixture_outdated} it proves
      false.
    </>
  )
}

function Verdict({ verdict, children }: Readonly<{ verdict: SecondOpinionVerdict; children: ReactNode }>) {
  return (
    <p
      data-testid="knowledge-review-second-opinion-measured"
      data-verdict={verdict}
      className={cn(
        'text-xs leading-relaxed text-muted-foreground',
        verdict === 'needed' && 'border-l-2 border-amber-500 pl-2',
      )}
    >
      {children}
    </p>
  )
}

function KnowledgeReviewForm({
  projectId,
  stored,
  mayChange,
}: Readonly<{ projectId: string; stored: KnowledgeReviewSettings; mayChange: boolean }>) {
  const modelLabel = useId()
  const switchLabel = useId()
  const secondLabel = useId()
  const budgetLabel = useId()
  const [enabled, setEnabled] = useState(stored.enabled)
  const [model, setModel] = useState(stored.model)
  const [secondOpinion, setSecondOpinion] = useState(stored.second_opinion)
  // Three states, and the form starts in the one the server answered with (KR-6): a number the
  // project chose, the installation's own number (an empty field, named by the placeholder), or no
  // limit at all. An empty field is NOT no limit any more, so the two cannot share a state.
  const [budgetText, setBudgetText] = useState(
    stored.budget_source === 'chosen' && stored.daily_budget !== null
      ? String(stored.daily_budget)
      : '',
  )
  const [noLimit, setNoLimit] = useState(stored.budget_source === 'unlimited')
  // The server's sentence for a refused save. Everything stays where the person left it.
  const [refusal, setRefusal] = useState('')
  const save = useSaveKnowledgeReviewSettings(projectId)

  const storedOffered = stored.models.some((m) => m.id === stored.model)
  const offered = stored.models.some((m) => m.id === model)
  const locked = !mayChange || save.isPending
  const defaultModel = stored.models.find((m) => m.is_default)
  const budget = readBudget(budgetText, ENTRIES)

  // Only what changed travels: a field left out keeps what is stored, so a save cannot undo a
  // change someone else made to another setting in the meantime.
  const change: KnowledgeReviewChange = {}
  if (enabled !== stored.enabled) change.enabled = enabled
  if (model !== stored.model) change.model = model
  if (secondOpinion !== stored.second_opinion) change.second_opinion = secondOpinion
  if (noLimit) {
    if (stored.budget_source !== 'unlimited') change.no_limit = true
  } else if (!budget.problem && budget.value !== null) {
    if (stored.budget_source !== 'chosen' || budget.value !== stored.daily_budget) {
      change.daily_budget = budget.value
    }
  } else if (!budget.problem && stored.budget_source !== 'default') {
    // An empty field with the box clear: back to the installation's default, which `0` asks for.
    change.daily_budget = 0
  }
  const changed = Object.keys(change).length > 0
  const savable = changed && !budget.problem && (change.model === undefined || offered)

  // A second opinion of the reviewer's own model is no second opinion; review-service judges the
  // family and says so in its own words.
  const secondChoices = stored.models.filter((m) => m.id !== model)
  const storedSecondOffered =
    stored.second_opinion === '' || stored.models.some((m) => m.id === stored.second_opinion)

  const edited = (apply: () => void) => {
    setRefusal('')
    apply()
  }

  const submit = () => {
    setRefusal('')
    save.mutate(change, {
      onSuccess: () => toast.success('Knowledge review saved. The next run and the next sweep use it.'),
      onError: (err) => setRefusal(extractApiError(err, 'Could not save the knowledge review settings')),
    })
  }

  return (
    <div className="space-y-6">
      {stored.unusable_reason && (
        <Notice tone="caution">
          <p className="font-medium">Knowledge reviews of this project wait until this is changed.</p>
          <p className="text-muted-foreground">{stored.unusable_reason}</p>
        </Notice>
      )}

      <div className="space-y-2">
        <div className="flex items-start justify-between gap-4">
          <div className="min-w-0 space-y-0.5">
            <p id={switchLabel} className="text-sm font-medium">
              Check this project’s knowledge
            </p>
            <p className="text-xs leading-relaxed text-muted-foreground">
              Off, nothing is swept or reviewed and nothing raises an alarm; entries keep the marks
              they already have.
            </p>
          </div>
          <Switch
            aria-labelledby={switchLabel}
            data-testid="knowledge-review-enabled"
            checked={enabled}
            onCheckedChange={(next) => edited(() => setEnabled(next))}
            disabled={locked}
            className="mt-0.5"
          />
        </div>
        <KnowledgeQueue stored={stored} />
      </div>

      <div className="space-y-2">
        <p id={modelLabel} className="text-sm font-medium">
          Model
        </p>
        {!stored.chosen && defaultModel && (
          <p className="text-xs text-muted-foreground" data-testid="knowledge-reviewer-default">
            This project has not chosen a knowledge reviewer. It is reviewed by{' '}
            <span className="text-foreground">{defaultModel.label}</span>, {defaultReason(stored)}.
          </p>
        )}
        {!storedOffered && (
          <div className="flex flex-wrap items-baseline gap-x-3 rounded-md border border-dashed px-3 py-2">
            <span className="font-mono text-xs">{stored.model}</span>
            <span className="text-xs text-muted-foreground">No longer offered — choose another</span>
          </div>
        )}
        <div role="radiogroup" aria-labelledby={modelLabel} className="grid gap-2">
          {stored.models.map((option) => (
            <label
              key={option.id}
              data-testid={`knowledge-reviewer-option-${option.id}`}
              className={cn(
                'flex cursor-pointer items-start gap-3 rounded-md border px-3 py-2.5 transition-colors',
                'hover:bg-muted/30 has-[:checked]:border-foreground/40 has-[:checked]:bg-muted/40',
                'has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
                'has-[:disabled]:cursor-not-allowed has-[:disabled]:hover:bg-transparent',
              )}
            >
              <input
                type="radio"
                name={`knowledge-review-model-${projectId}`}
                value={option.id}
                checked={model === option.id}
                onChange={() => edited(() => setModel(option.id))}
                disabled={locked}
                className="mt-0.5 h-4 w-4 shrink-0 accent-foreground"
              />
              <span className="min-w-0 flex-1 space-y-0.5">
                <span className="flex flex-wrap items-baseline gap-x-2">
                  <span className="text-sm font-medium">{option.label}</span>
                  <span className="font-mono text-xs text-muted-foreground [overflow-wrap:anywhere]">
                    {option.id}
                  </span>
                </span>
                <span className="block text-xs leading-relaxed text-muted-foreground">
                  <HowMeasured option={option} stored={stored} />
                </span>
              </span>
              {option.is_default && (
                <span className="shrink-0 text-xs text-muted-foreground">Default</span>
              )}
            </label>
          ))}
        </div>
      </div>

      <div className="grid gap-5 sm:grid-cols-2">
        <div className="min-w-0 space-y-1.5">
          <label id={secondLabel} htmlFor={`${secondLabel}-select`} className="text-sm font-medium">
            Second opinion
          </label>
          <select
            id={`${secondLabel}-select`}
            data-testid="knowledge-review-second-opinion"
            className="h-9 w-full min-w-0 truncate rounded-md border bg-background px-2 text-sm text-foreground disabled:cursor-not-allowed disabled:opacity-50"
            value={secondOpinion}
            onChange={(e) => edited(() => setSecondOpinion(e.target.value))}
            disabled={locked}
          >
            <option value="">None</option>
            {!storedSecondOffered && (
              <option value={stored.second_opinion}>{stored.second_opinion} (no longer offered)</option>
            )}
            {secondChoices.map((option) => (
              <option key={option.id} value={option.id}>
                {option.label}
              </option>
            ))}
          </select>
          <SecondOpinionMeasured option={stored.models.find((m) => m.id === model)} model={model} />
          <p className="text-xs leading-relaxed text-muted-foreground">
            Every verdict that marks an entry — outdated, replaced, disputed — is asked of this model
            too, blind to the first answer. When the two disagree, the mark is held: the journal shows it
            with the reason, and nobody applies it. With none, marks apply on their own.
          </p>
        </div>

        <DailyBudgetField
          id={budgetLabel}
          label="Entries a day"
          testId="knowledge-review-daily-budget"
          value={budgetText}
          problem={budget.problem}
          resetsAt={stored.queue.resets_at}
          unit={ENTRIES}
          disabled={locked}
          onChange={(value) => edited(() => setBudgetText(value))}
          defaultBudget={stored.budget_default}
          noLimit={{
            checked: noLimit,
            onChange: (next) => edited(() => setNoLimit(next)),
          }}
        />
      </div>

      <div className="space-y-1 text-xs text-muted-foreground">
        <p>
          A model is measured on what the project already knows the answer to — the replacements its
          authors declared, the pairs found unrelated, the statements its code proves — read without
          seeing that answer. Changing the model starts a new measurement.
        </p>
        <p>
          The measurement holds no mark back: marks apply on their own, and only a second opinion that
          disagrees holds one.
        </p>
      </div>

      {mayChange ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="outline" onClick={submit} disabled={!savable || save.isPending}>
            {save.isPending ? 'Saving…' : 'Save knowledge review'}
          </Button>
          {refusal && (
            <p role="alert" className="text-sm text-destructive">
              {refusal}
            </p>
          )}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          Changing it needs <GrantName>{grantLabel('project_feature', 'review', 'edit')}</GrantName>.
        </p>
      )}
    </div>
  )
}
