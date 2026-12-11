import { useId, useState } from 'react'
import { ScanSearch } from 'lucide-react'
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
import { Label } from '@/components/ui/label'
import { grantLabel } from '@/features/admin/roles/catalog'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { Notice } from '@/features/review/components/Notice'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import {
  useReviewSettings,
  useSaveReviewSettings,
  type ReviewSettings,
} from './api/use-review-settings'
import { useProjectSettingsContext } from './use-settings-context'

/** Settings > Code review: the route element. */
export default function ProjectReviewSettings() {
  const { project } = useProjectSettingsContext()
  return <ReviewSettingsSection project={project} />
}

/**
 * Which model reviews this project's changes, and the language its findings are
 * written in (ADR-165).
 *
 * The choices are review-service's: the page draws what the server offers and holds
 * no list of its own. Changing either re-reviews every file on the next run, because
 * both are part of who reviewed — the page says so before the change is made.
 *
 * It answers to `Code Review · Edit`, the grant of the Auto-review switch: a new
 * reviewer spends model time for everyone who starts a review. A reader sees the
 * choice and which grant changes it, not a Save that answers 403.
 */
export function ReviewSettingsSection({
  project,
}: Readonly<{ project: Pick<Project, 'id' | 'owner_id'> }>) {
  const canOnProject = useCanOnProject()
  const mayChange = canOnProject(project, 'review', 'edit')
  const read = useReviewSettings(project.id)

  let body
  if (read.isPending) {
    body = <p className="text-sm text-muted-foreground">Reading the reviewer…</p>
  } else if (read.isError) {
    // Never an empty form: a form with nothing selected reads as "no reviewer", and
    // a Save from it would overwrite a choice the page never saw.
    body = (
      <p className="text-sm text-destructive">
        {extractApiError(read.error, 'Could not read this project’s reviewer')}
      </p>
    )
  } else {
    body = (
      <ReviewerForm
        // A saved answer replaces the stored state, and the form starts over from it.
        key={`${read.data.model}\n${read.data.language}`}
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
          <ScanSearch className="h-4 w-4" />
          Code review
        </CardTitle>
        <CardDescription>
          The model that reviews this project’s changes, and the language its findings are
          written in.
        </CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}

function ReviewerForm({
  projectId,
  stored,
  mayChange,
}: Readonly<{ projectId: string; stored: ReviewSettings; mayChange: boolean }>) {
  const modelLabel = useId()
  const languageId = useId()
  const [model, setModel] = useState(stored.model)
  const [language, setLanguage] = useState(stored.language)
  // The server's sentence for a refused save. The choice stays where the person left it.
  const [refusal, setRefusal] = useState('')
  const save = useSaveReviewSettings(projectId)

  const storedModelOffered = stored.models.some((m) => m.id === stored.model)
  const storedLanguageOffered = stored.languages.some((l) => l.code === stored.language)
  const offered =
    stored.models.some((m) => m.id === model) && stored.languages.some((l) => l.code === language)
  const changed = model !== stored.model || language !== stored.language
  const locked = !mayChange || save.isPending

  const submit = () => {
    setRefusal('')
    save.mutate(
      { model, language },
      {
        onSuccess: () => toast.success('Reviewer saved. The next review runs with it.'),
        onError: (err) => setRefusal(extractApiError(err, 'Could not save the reviewer')),
      },
    )
  }

  return (
    <div className="space-y-5">
      {stored.unusable_reason && (
        <Notice tone="caution">
          <p className="font-medium">
            Reviews of this project are refused until another reviewer is chosen.
          </p>
          <p className="text-muted-foreground">{stored.unusable_reason}</p>
        </Notice>
      )}
      {!stored.chosen && (
        <p className="text-sm text-muted-foreground">
          This project has not chosen a reviewer yet — reviews run with the defaults marked
          below.
        </p>
      )}

      <div className="space-y-2">
        <p id={modelLabel} className="text-sm font-medium">
          Model
        </p>
        {!storedModelOffered && (
          <div className="flex flex-wrap items-baseline gap-x-3 rounded-md border border-dashed px-3 py-2">
            <span className="font-mono text-xs">{stored.model}</span>
            <span className="text-xs text-muted-foreground">No longer offered — choose another</span>
          </div>
        )}
        <div role="radiogroup" aria-labelledby={modelLabel} className="grid gap-2 sm:grid-cols-2">
          {stored.models.map((option) => (
            <label
              key={option.id}
              className={cn(
                'flex cursor-pointer items-center gap-3 rounded-md border px-3 py-2 transition-colors',
                'hover:bg-muted/30 has-[:checked]:border-foreground/40 has-[:checked]:bg-muted/40',
                'has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
                'has-[:disabled]:cursor-not-allowed has-[:disabled]:hover:bg-transparent',
              )}
            >
              <input
                type="radio"
                name={`review-model-${projectId}`}
                value={option.id}
                checked={model === option.id}
                onChange={() => {
                  setRefusal('')
                  setModel(option.id)
                }}
                disabled={locked}
                className="h-4 w-4 shrink-0 accent-foreground"
              />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-medium">{option.label}</span>
                <span className="block truncate font-mono text-xs text-muted-foreground">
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

      <div className="space-y-1.5">
        <Label htmlFor={languageId}>Language</Label>
        <select
          id={languageId}
          value={language}
          disabled={locked}
          onChange={(e) => {
            setRefusal('')
            setLanguage(e.target.value)
          }}
          className="block h-9 w-full max-w-xs rounded-md border bg-background px-3 text-sm text-foreground disabled:cursor-not-allowed disabled:opacity-70"
        >
          {!storedLanguageOffered && (
            <option value={stored.language} disabled>
              {stored.language} (no longer offered)
            </option>
          )}
          {stored.languages.map((option) => (
            <option key={option.code} value={option.code}>
              {option.is_default ? `${option.name} (default)` : option.name}
            </option>
          ))}
        </select>
        <p className="text-xs text-muted-foreground">
          Titles, explanations and suggestions are written in it. Code, paths and quoted lines
          stay as they are, and comments already published to a merge request keep their
          language.
        </p>
      </div>

      <div className="space-y-1 text-xs text-muted-foreground">
        <p>
          Changing the model or the language reviews every file again on the next run —
          findings written by one reviewer are not reused for another.
        </p>
        <p>
          A second pass then checks each finding against the diff. It runs on the review
          worker’s own model and writes nothing you read.
        </p>
      </div>

      {mayChange ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant="outline"
            onClick={submit}
            disabled={!changed || !offered || save.isPending}
          >
            {save.isPending ? 'Saving…' : 'Save reviewer'}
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
