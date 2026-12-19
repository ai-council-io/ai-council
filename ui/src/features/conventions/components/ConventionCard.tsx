import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Markdown } from '@/components/common/Markdown'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { Trash2, CheckCircle2, Pencil, Link2 } from 'lucide-react'
import { AuthorBadges } from '@/components/common/AuthorBadges'
import { SelectCheckbox } from '@/features/transfer/components/SelectCheckbox'
import { cn } from '@/lib/utils'
import { DeletedBadge } from './DeletedNotice'
import { isDeleted } from '../lib/filter-conventions'
import { RetiredBadge } from './RetiredNotice'
import { OverridesDefaultBadge } from './OverridesDefaultNotice'
import { BindsNothingBadge } from './BindsNothingNotice'
import { ContractIssueBadge } from './ContractIssueNotice'
import { AudienceBadge } from './AudienceNotice'
import { ConventionSeverityBadge } from './ConventionSeverityBadge'
import type { ConventionItem } from '../api/use-conventions'

interface ConventionCardProps {
  convention: ConventionItem
  onDelete: (fqn: string) => void
  onEdit: (fqn: string) => void
  onApprove?: (fqn: string) => void
  selected?: boolean
  onSelect?: (fqn: string) => void
  compact?: boolean
  /** Multi-select ("copy to project") mode: show a checkbox, clicking the
   *  card toggles it instead of opening the detail panel. */
  selectable?: boolean
  checked?: boolean
  onToggleCheck?: (fqn: string) => void
}

/**
 * Summary tile for a convention.
 *
 * Click the tile to open the detail panel. The inline "Bound to N entities"
 * expansion was removed — the bound list now lives in the detail panel, so
 * the card stays a scannable summary.
 */
export function ConventionCard({
  convention,
  onDelete,
  onEdit,
  onApprove,
  selected,
  onSelect,
  compact,
  selectable,
  checked,
  onToggleCheck,
}: ConventionCardProps) {
  const c = convention

  return (
    <Card
      className={cn(
        'overflow-hidden transition-colors',
        (selected || (selectable && checked)) && 'ring-2 ring-primary',
        (selectable || onSelect) && 'cursor-pointer hover:bg-accent/50',
      )}
      onClick={() =>
        selectable ? onToggleCheck?.(c.fqn) : onSelect?.(c.fqn)
      }
    >
      <CardHeader className="pb-2 pt-3 px-4">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2 flex-wrap">
            {selectable && (
              <SelectCheckbox
                checked={!!checked}
                onToggle={() => onToggleCheck?.(c.fqn)}
                label={`Select ${c.name}`}
              />
            )}
            <ConventionSeverityBadge severity={c.severity} />
            {c.is_draft && (
              <Badge className="bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30">
                draft
              </Badge>
            )}
            <Badge variant="outline">{c.category}</Badge>
            {c.scope === 'project' && <Badge variant="secondary">project-wide</Badge>}
            <AudienceBadge audience={c.audience ?? 'authoring'} />
            {c.overrides_default && <OverridesDefaultBadge />}
            {c.binds_nothing && <BindsNothingBadge scope={c.scope} />}
            {!c.binds_nothing && c.contract_issue && <ContractIssueBadge />}
            {/* Same three-way split as the detail panel. The list is where an
                admin scans for what changed, so labelling a deletion "disabled"
                here hides it at exactly the moment it should stand out. */}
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
          </div>
          <div
            className={cn('flex items-center gap-0.5', selectable && 'hidden')}
            onClick={(e) => e.stopPropagation()}
          >
            {/* Labels carry the rule name: in a list of dozens, "Edit" alone
                leaves a screen-reader user with identical buttons per row. */}
            {c.is_draft && onApprove && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="sm"
                    className="h-7 w-7 p-0 text-muted-foreground hover:text-primary"
                    onClick={() => onApprove(c.fqn)}
                    aria-label={`Approve draft ${c.name}`}
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>Approve draft</TooltipContent>
              </Tooltip>
            )}
            <Button
              variant="ghost"
              size="sm"
              className="h-7 w-7 p-0 text-muted-foreground hover:text-foreground"
              onClick={() => onEdit(c.fqn)}
              aria-label={`Edit ${c.name}`}
            >
              <Pencil className="h-3.5 w-3.5" />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              className="h-7 w-7 p-0 text-muted-foreground hover:text-destructive"
              onClick={() => onDelete(c.fqn)}
              aria-label={`Delete ${c.name}`}
            >
              <Trash2 className="h-3.5 w-3.5" />
            </Button>
          </div>
        </div>
        <ConventionTitle convention={c} selected={selected} onSelect={selectable ? undefined : onSelect} />
      </CardHeader>
      <CardContent className="px-4 pb-3 pt-0 space-y-2">
        {!compact && (
          <Markdown
            content={c.description.replace(/(?<!\n)\n(?!\n)/g, '\n\n')}
            className="text-muted-foreground [&_p]:mb-2.5 [&_p]:leading-relaxed [&_strong]:text-foreground [&_li]:leading-relaxed line-clamp-3"
          />
        )}

        <ConventionMetadata convention={c} />
      </CardContent>
    </Card>
  )
}


function ConventionTitle({ convention, selected, onSelect }: Pick<ConventionCardProps, 'convention' | 'selected' | 'onSelect'>) {
  return (
    <h3 className="mt-1 text-sm font-semibold [overflow-wrap:anywhere]">
      {onSelect ? (
        <button type="button" data-list-entry={convention.fqn} aria-current={selected || undefined}
          className="rounded-sm text-left hover:underline focus-visible:outline-2 focus-visible:outline-ring"
          onClick={(event) => {
            event.stopPropagation()
            onSelect(convention.fqn)
          }}>
          {convention.name}
        </button>
      ) : convention.name}
    </h3>
  )
}

function ConventionMetadata({ convention: c }: Pick<ConventionCardProps, 'convention'>) {
  return (
    <div className="flex items-center gap-3 text-xs text-muted-foreground">
      {c.authors && c.authors.length > 0 && <AuthorBadges authors={c.authors} />}
      {c.scope === 'entity' && c.bound_count > 0 && (
        <span className="flex items-center gap-1">
          <Link2 className="h-3 w-3" />
          {c.bound_count} bound
        </span>
      )}
    </div>
  )
}
