import { useState, type Ref } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Separator } from '@/components/ui/separator'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { Markdown } from '@/components/common/Markdown'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { ArrowLeft, X, Pencil, Trash2, Link2, RotateCcw } from 'lucide-react'
import { extractApiError } from '@/lib/api-errors'
import { AuthorBadges } from '@/components/common/AuthorBadges'
import { ConventionForm, type ConventionFormValues } from './ConventionForm'
import { parseGlobs } from '../lib/path-globs'
import { parseBindingConditions } from '../lib/binding-conditions'
import { BoundEntitiesList } from './BoundEntitiesList'
import { RetiredBadge, RetiredNotice } from './RetiredNotice'
import {
  OverridesDefaultBadge,
  OverridesDefaultNotice,
} from './OverridesDefaultNotice'
import { DeletedBadge, DeletedNotice } from './DeletedNotice'
import { isDeleted } from '../lib/filter-conventions'
import { BindsNothingBadge, BindsNothingNotice } from './BindsNothingNotice'
import { ContractIssueBadge, ContractIssueNotice } from './ContractIssueNotice'
import { AudienceBadge, AudienceNotice } from './AudienceNotice'
import { ConventionSeverityBadge } from './ConventionSeverityBadge'
import type { ConventionItem, ConventionUpdateInput } from '../api/use-conventions'

/**
 * What a save came to, as the page reports it back to the form. The form needs more than
 * "it failed": a conflict (ADR-148) keeps the person's text and asks for a deliberate overwrite,
 * any other failure is the page's toast.
 */
export type SaveOutcome = { ok: true } | { ok: false; conflict: boolean; reason: string }

interface ConventionDetailPanelProps {
  detail: ConventionItem | undefined
  isLoading: boolean
  error?: unknown
  onRetry?: () => void
  focusRef?: Ref<HTMLDivElement>
  editing: boolean
  isSaving: boolean
  onClose: () => void
  onStartEdit: () => void
  onCancelEdit: () => void
  onSave: (fqn: string, data: ConventionUpdateInput) => Promise<SaveOutcome>
  onDelete: () => void
  /** Puts a deleted convention back into delivery; absent hides the affordance. */
  onRestore?: () => void
  /** Display name of whoever deleted it, when resolvable. */
  deletedByName?: string
  /** Display name of the convention that superseded this one, when loaded. */
  successorName?: string
  /** Opens the successor in this panel — drill across, not away. */
  onOpenSuccessor?: (fqn: string) => void
}

/**
 * Detail panel for a selected convention.
 *
 * Same pattern as the Knowledge DetailPanel: view and edit modes live in one
 * location; the user never loses list context.
 */
export function ConventionDetailPanel({ focusRef, ...props }: ConventionDetailPanelProps) {
  return (
    <div ref={focusRef} tabIndex={-1} className="flex h-full min-h-0 flex-col gap-2">
      <Button variant="ghost" size="sm" onClick={props.onClose} aria-label="Back to conventions"
        data-list-back className="h-10 shrink-0 self-start lg:hidden">
        <ArrowLeft className="h-4 w-4" /> Conventions
      </Button>
      <div className="min-h-0 flex-1">
        <ConventionDetail {...props} />
      </div>
    </div>
  )
}

function ConventionDetail(props: ConventionDetailPanelProps) {
  const { detail, isLoading, error, onClose, onRetry } = props
  if (isLoading || !detail) {
    return <DetailState loading={isLoading} error={error} onClose={onClose} onRetry={onRetry} />
  }

  return props.editing ? (
    <EditMode key={detail.fqn} detail={detail} isSaving={props.isSaving} onCancel={props.onCancelEdit} onSave={props.onSave} />
  ) : (
    <ViewMode
      detail={detail}
      onClose={onClose}
      onEdit={props.onStartEdit}
      onDelete={props.onDelete}
      onRestore={props.onRestore}
      deletedByName={props.deletedByName}
      successorName={props.successorName}
      onOpenSuccessor={props.onOpenSuccessor}
    />
  )
}

function DetailState({ loading, error, onClose, onRetry }: {
  loading: boolean
  error: unknown
  onClose: () => void
  onRetry?: () => void
}) {
  return (
    <Card className="h-full overflow-y-auto p-4">
      <Button variant="ghost" size="sm" aria-label="Close panel" onClick={onClose}
        className="ml-auto hidden lg:flex"><X className="h-4 w-4" /></Button>
      {loading ? <LoadingSpinner /> : (
        <div className="space-y-3">
          <p role="alert">{extractApiError(error, 'Convention could not be loaded.')}</p>
          {onRetry && <Button variant="outline" onClick={onRetry}>Retry</Button>}
        </div>
      )}
    </Card>
  )
}

function ViewMode({
  detail,
  onClose,
  onEdit,
  onDelete,
  onRestore,
  deletedByName,
  successorName,
  onOpenSuccessor,
}: {
  detail: ConventionItem
  onClose: () => void
  onEdit: () => void
  onDelete: () => void
  onRestore?: () => void
  deletedByName?: string
  successorName?: string
  onOpenSuccessor?: (fqn: string) => void
}) {
  const c = detail
  const boundEntities = c.bound_entities ?? []

  return (
    <Card className="h-full min-w-0 overflow-y-auto [overflow-wrap:anywhere]" data-testid="convention-detail-scroll">
      <CardHeader className="shrink-0 pb-3">
        <div className="flex items-start justify-between gap-2">
          <div className="space-y-2 min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <ConventionSeverityBadge severity={c.severity} />
              <Badge variant="outline">{c.category}</Badge>
              {c.scope === 'project' && <Badge variant="secondary">project-wide</Badge>}
              <AudienceBadge audience={c.audience ?? 'authoring'} />
              {c.overrides_default && <OverridesDefaultBadge />}
              {c.binds_nothing && <BindsNothingBadge scope={c.scope} />}
              {!c.binds_nothing && c.contract_issue && <ContractIssueBadge />}
              {/* Three ways a rule can be inactive, three different actions for
                  the reader: policy (retired), a person's deletion (restorable),
                  or a plain toggle. Showing one label for all three is how the
                  toggle starts looking broken. */}
              {!c.enabled &&
                (c.retired_by ? (
                  <RetiredBadge />
                ) : isDeleted(c) ? (
                  <DeletedBadge />
                ) : (
                  <Badge variant="secondary" className="opacity-50">
                    disabled
                  </Badge>
                ))}
              {c.is_draft && (
                <Badge className="bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30">
                  draft
                </Badge>
              )}
            </div>
            <h2 className="text-lg font-semibold break-words">{c.name}</h2>
            {c.overrides_default && <OverridesDefaultNotice />}
            {c.binds_nothing && <BindsNothingNotice scope={c.scope} />}
            {!c.binds_nothing && c.contract_issue && (
              <ContractIssueNotice issue={c.contract_issue} />
            )}
            <AudienceNotice audience={c.audience ?? 'authoring'} />
            {/* `isDeleted` rather than the stamp: `deleted_at` is kept as history
                after a restore, so testing the stamp alone left a red "Deleted
                on …" notice sitting on a rule that was live again. One predicate
                for every reader, so the badge, the notice, the Restore button
                and the list filter cannot drift apart again. */}
            {isDeleted(c) && c.deleted_at && (
              <DeletedNotice deletedAt={c.deleted_at} deletedByName={deletedByName} />
            )}
            {c.retired_by && c.superseded_by_fqn && (
              <RetiredNotice
                retiredBy={c.retired_by}
                supersededByFqn={c.superseded_by_fqn}
                successorName={successorName}
                onOpenSuccessor={onOpenSuccessor}
              />
            )}
          </div>
          {/* aria-label on every icon-only button: the tooltip text is not an
              accessible name, so without it a screen reader announces four
              identical bare "button"s. */}
          <div className="flex items-center gap-1 shrink-0">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="sm"
                  className="h-8 w-8 p-0"
                  onClick={onEdit}
                  aria-label="Edit convention"
                >
                  <Pencil className="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Edit convention</TooltipContent>
            </Tooltip>
            {/* One slot, one meaning: a deleted rule offers Restore where a live
                one offers Delete. Showing both invites deleting what is already
                deleted, which does nothing and reads as a broken button. */}
            {isDeleted(c) && onRestore ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-8 w-8 p-0 hover:text-foreground"
                    onClick={onRestore}
                    aria-label="Restore convention"
                  >
                    <RotateCcw className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Restore convention</TooltipContent>
              </Tooltip>
            ) : (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-8 w-8 p-0 hover:text-destructive"
                    onClick={onDelete}
                    aria-label="Delete convention"
                  >
                    <Trash2 className="h-4 w-4" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Delete convention</TooltipContent>
              </Tooltip>
            )}
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  variant="ghost"
                  size="sm"
                  className="hidden h-8 w-8 p-0 lg:inline-flex"
                  onClick={onClose}
                  aria-label="Close panel"
                >
                  <X className="h-4 w-4" />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Close panel</TooltipContent>
            </Tooltip>
          </div>
        </div>
      </CardHeader>

      <Separator className="shrink-0" />

      <CardContent className="space-y-4 pt-4">
        <div className="rounded-md border p-4">
          <Markdown
            content={c.description.replace(/(?<!\n)\n(?!\n)/g, '\n\n')}
            className="[&_p]:mb-2.5 [&_p]:leading-relaxed [&_strong]:text-foreground [&_li]:leading-relaxed"
          />
        </div>

        {c.authors && c.authors.length > 0 && (
          <div className="flex items-center gap-2 text-xs text-muted-foreground">
            <span>Authors:</span>
            <AuthorBadges authors={c.authors} maxDisplay={5} />
          </div>
        )}

        {c.scope === 'entity' && (
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-xs text-muted-foreground font-medium">
              <Link2 className="h-3 w-3" />
              Bound to {c.bound_count} {c.bound_count === 1 ? 'entity' : 'entities'}
            </div>
            {boundEntities.length > 0 && <BoundEntitiesList entities={boundEntities} />}
          </div>
        )}

        {c.scope === 'path' && (
          <div className="space-y-1">
            <div className="text-xs text-muted-foreground font-medium">
              Paths this rule governs:
            </div>
            {(c.path_globs ?? []).length > 0 ? (
              <ul className="text-xs font-mono space-y-0.5">
                {(c.path_globs ?? []).map((glob) => (
                  <li key={glob} className="break-all">
                    {glob}
                  </li>
                ))}
              </ul>
            ) : (
              /* Said here rather than left blank: a path rule with no globs reaches
                 no file, and an empty area reads as "nothing to configure". */
              <p className="text-xs text-destructive">
                None — this rule reaches no file. Edit it and add at least one path.
              </p>
            )}
          </div>
        )}

        {c.binding_conditions && (
          <div className="space-y-1">
            <div className="text-xs text-muted-foreground font-medium">Binding conditions:</div>
            <pre className="text-xs font-mono bg-muted rounded-md p-2 overflow-x-auto whitespace-pre-wrap">
              {JSON.stringify(c.binding_conditions, null, 2)}
            </pre>
          </div>
        )}

        <div className="text-xs text-muted-foreground font-mono break-all pt-2 border-t">
          {c.fqn}
        </div>
      </CardContent>
    </Card>
  )
}

function EditMode({
  detail,
  isSaving,
  onCancel,
  onSave,
}: {
  detail: ConventionItem
  isSaving: boolean
  onCancel: () => void
  onSave: (fqn: string, data: ConventionUpdateInput) => Promise<SaveOutcome>
}) {
  const initial: ConventionFormValues = {
    name: detail.name,
    description: detail.description,
    severity: detail.severity,
    category: detail.category,
    scope: detail.scope,
    audience: detail.audience ?? 'authoring',
    pathGlobsText: (detail.path_globs ?? []).join('\n'),
    bindingJson: detail.binding_conditions
      ? JSON.stringify(detail.binding_conditions, null, 2)
      : '',
  }

  // Parent remounts this component via `key={detail.fqn}` when the user
  // switches conventions, so initial state never needs to be re-synced from
  // props mid-life.
  const [values, setValues] = useState<ConventionFormValues>(initial)
  const [isValid, setIsValid] = useState(true)
  // The body this edit is composed over (ADR-148), fixed when the form opens. A detail refreshed
  // underneath the form must not re-sign the edit over text the person never saw — overwriting a
  // newer version is the explicit "Save over their change" below, never a side effect of a refetch.
  const [baseHash, setBaseHash] = useState(detail.content_hash ?? '')
  const [conflict, setConflict] = useState<string | null>(null)
  // Their version has arrived once the detail's hash differs from the one this edit was based on.
  const theirs = conflict !== null && (detail.content_hash ?? '') !== baseHash ? detail : null

  const save = async (expectedHash: string) => {
    const outcome = await onSave(detail.fqn, {
      name: values.name,
      description: values.description,
      severity: values.severity,
      category: values.category,
      scope: values.scope,
      audience: values.audience,
      // Entity scope only, as in the create dialog. `null` on the update leaves whatever
      // is stored — the form hides the field on other scopes, and a hidden value must not
      // be sent (the server refuses conditions on them, ADR-140).
      binding_conditions:
        values.scope === 'entity' ? parseBindingConditions(values.bindingJson) : null,
      path_globs: values.scope === 'path' ? parseGlobs(values.pathGlobsText) : [],
      expected_content_hash: expectedHash,
    })
    // Any other failure is the page's toast; the form, and the person's text, stay as they are.
    setConflict(outcome && !outcome.ok && outcome.conflict ? outcome.reason : null)
  }

  const handleSave = () => void save(baseHash)

  const handleSaveOver = () => {
    if (!theirs) return
    const current = theirs.content_hash ?? ''
    setBaseHash(current)
    void save(current)
  }

  return (
    <Card className="flex h-full flex-col overflow-hidden">
      <CardHeader className="shrink-0 pb-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-lg font-semibold">Edit convention</h2>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className="h-8 w-8 p-0"
                onClick={onCancel}
                disabled={isSaving}
              >
                <X className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Cancel edit</TooltipContent>
          </Tooltip>
        </div>
      </CardHeader>

      <Separator className="shrink-0" />

      <CardContent className="min-h-0 flex-1 overflow-y-auto pt-4 space-y-4">
        {conflict !== null && (
          <div
            role="alert"
            className="rounded-md border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs"
          >
            <p className="font-medium text-foreground">
              This rule was changed by someone else after you opened it
            </p>
            <p className="mt-1 text-muted-foreground">
              Nothing was saved, and your edits are still in the form below.
              {theirs
                ? ' Their current version is shown here — take what you need from it, then save over their change.'
                : ' Loading their current version…'}
            </p>
            {theirs && (
              <div className="mt-2 space-y-1 rounded border bg-background/60 p-2">
                <div className="font-medium text-foreground break-words">{theirs.name}</div>
                <div className="whitespace-pre-wrap break-words text-muted-foreground">
                  {theirs.description}
                </div>
              </div>
            )}
            {theirs && (
              <div className="mt-2 flex justify-end">
                <Button size="sm" variant="outline" onClick={handleSaveOver} disabled={isSaving}>
                  Save over their change
                </Button>
              </div>
            )}
          </div>
        )}
        <ConventionForm
          idPrefix={`edit-${detail.fqn}`}
          initialValues={initial}
          onChange={(next, valid) => {
            setValues(next)
            setIsValid(valid)
          }}
        />
      </CardContent>

      {/* Pinned action bar — stays reachable while the form body scrolls. */}
      <div className="shrink-0 flex justify-end gap-2 border-t p-4">
        <Button variant="outline" onClick={onCancel} disabled={isSaving}>
          Cancel
        </Button>
        <Button onClick={handleSave} disabled={!isValid || isSaving}>
          {isSaving ? 'Saving...' : 'Save'}
        </Button>
      </div>
    </Card>
  )
}
