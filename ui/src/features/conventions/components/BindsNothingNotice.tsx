import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { Unlink } from 'lucide-react'
import type { ConventionItem } from '../api/use-conventions'

type Scope = ConventionItem['scope']

/**
 * Marks an entity-scope rule that carries no binding condition at all.
 *
 * This is not "matched nothing today" — that rule starts working the moment a
 * matching entity appears, and is not flagged. This one is inert by
 * construction: binding evaluates conditions against entities, so an empty
 * condition list can never select one. The rule is delivered to nobody, and
 * rebinding will never change that.
 *
 * Rules end up here because the create path used to accept a mis-shaped
 * `binding_conditions` and silently store it with the conditions dropped (fixed
 * 2026-07-24 — the API now answers 422). The rows written before that fix are
 * still in the graph, and without this badge they read as ordinary coverage:
 * a rule in the list, a rule the author believes is protecting something.
 *
 * Styled as a warning, not an error — nothing is failing, but this needs a
 * human decision: rewrite the conditions, or delete the rule.
 *
 * Since ADR-111 a PATH rule with no globs is the same fact, and the server flags
 * it the same way — so the wording follows the scope instead of calling every
 * such rule an entity rule.
 */
export function BindsNothingBadge({ scope = 'entity' }: { scope?: Scope }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge
          variant="secondary"
          className="gap-1 border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300"
        >
          <Unlink className="h-3 w-3" />
          binds nothing
        </Badge>
      </TooltipTrigger>
      <TooltipContent>
        {scope === 'path'
          ? 'No path globs, so this rule matches no file and is delivered to nobody.'
          : 'No binding conditions, so this rule can never attach to an entity and is delivered to nobody.'}
      </TooltipContent>
    </Tooltip>
  )
}

/**
 * The same fact in the detail panel, with the two ways out — which the badge
 * has no room to say.
 */
export function BindsNothingNotice({ scope = 'entity' }: { scope?: Scope }) {
  return (
    <div className="rounded-md border border-amber-500/25 bg-amber-500/5 px-3 py-2 text-xs">
      <div className="flex items-center gap-1.5">
        <Unlink className="h-3.5 w-3.5 shrink-0 text-amber-600 dark:text-amber-400" />
        <span className="font-medium text-foreground">
          This rule is delivered to nobody
        </span>
      </div>
      <p className="mt-1 text-muted-foreground">
        {scope === 'path'
          ? 'It governs a place but names no path, so it matches no file — not even one created later. Edit it and add at least one path, switch it to project scope so it reaches every file, or delete it.'
          : 'It is scoped to entities but has no binding conditions, so there is nothing to match against — no rebind will attach it to anything. Rules look like this when their conditions were lost on creation. Edit it and add conditions, switch it to project scope so it reaches every file, or delete it.'}
      </p>
    </div>
  )
}
