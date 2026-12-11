import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { Split } from 'lucide-react'

/**
 * Marks a stored rule whose binding does not match its scope (ADR-148): a project or
 * path rule still carrying conditions, an entity or project rule carrying globs. Each
 * scope binds exactly one way, so the leftover half is never consulted — yet it reads
 * as a binding to anyone looking at the rule, and before ADR-148 an entity rule moved
 * to another scope also kept the entity bindings its old conditions had made.
 *
 * What it does not do: repair anything. Whether leftover conditions were meant as an
 * entity rule is the author's call; editing the rule is the repair, because the form
 * sends only the half its scope uses and the server clears the rest.
 *
 * Not shown beside `binds_nothing`: that notice already explains a rule that reaches
 * nobody, and two notices for one fact read as two problems.
 */
export function ContractIssueBadge() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge
          variant="secondary"
          className="gap-1 border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300"
        >
          <Split className="h-3 w-3" />
          binding mismatch
        </Badge>
      </TooltipTrigger>
      <TooltipContent>
        This rule carries a binding its scope never consults. Open it to see what, and edit it to
        clear the leftover.
      </TooltipContent>
    </Tooltip>
  )
}

/** The same fact in the detail panel, in the server's own sentence. */
export function ContractIssueNotice({ issue }: { issue: string }) {
  return (
    <div className="rounded-md border border-amber-500/25 bg-amber-500/5 px-3 py-2 text-xs">
      <div className="flex items-center gap-1.5">
        <Split className="h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
        <span className="font-medium text-foreground">
          This rule&apos;s binding does not match its scope
        </span>
      </div>
      <p className="mt-1 break-words text-muted-foreground">{issue}</p>
      <p className="mt-1 text-muted-foreground">
        Editing the rule fixes it: the form keeps only what the chosen scope uses, and saving
        clears the rest.
      </p>
    </div>
  )
}
