import { Gauge } from 'lucide-react'
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { ModelTokens, TurnCompleteEvent } from '../types/chat-events'
import { CAP_KINDS, KIND_LABELS, formatTokenCount, kindTotals, type CapKind } from '../lib/token-format'


// TokenBreakdownModal — what one turn spent, by model and kind of token.
//
// Opened from a turn's footer. Kinds are rows and models columns, so a turn that used a
// subagent on another model reads side by side. No price: the product keeps none (owner
// decision 2026-10-28), and the kinds are never folded into one number — any weights that
// would do it are a price.


export interface TokenBreakdownModalProps {
  /** When non-null, the dialog is open on this turn. */
  event: TurnCompleteEvent | null
  onClose: () => void
}


/** The split a kind carries inside it, when the vendor reported one. */
function detail(kind: CapKind, m: ModelTokens): string | null {
  if (kind === 'output_tokens' && m.thinking_tokens > 0) {
    return `${formatTokenCount(m.thinking_tokens)} thinking`
  }
  if (kind === 'cache_creation_tokens'
    && (m.cache_creation_five_minute_tokens > 0 || m.cache_creation_one_hour_tokens > 0)) {
    return `${formatTokenCount(m.cache_creation_five_minute_tokens)} 5 min · `
      + `${formatTokenCount(m.cache_creation_one_hour_tokens)} 1 h`
  }
  return null
}


function Cell({ value, note }: { value: number; note?: string | null }) {
  return (
    <td className="px-2 py-1.5 text-right align-top">
      <span className="font-mono tabular-nums">{formatTokenCount(value)}</span>
      {note ? <span className="block text-[11px] text-muted-foreground">{note}</span> : null}
    </td>
  )
}


function ModelTableHead({ models, withTotals }: { models: ModelTokens[]; withTotals: boolean }) {
  return (
    <thead>
      <tr className="text-xs text-muted-foreground">
        <th className="px-2 py-1 text-left font-normal">Kind</th>
        {models.map((m) => (
          <th key={m.model} className="px-2 py-1 text-right font-mono font-normal">
            {m.model || 'model not named'}
          </th>
        ))}
        {withTotals ? <th className="px-2 py-1 text-right font-normal">All models</th> : null}
      </tr>
    </thead>
  )
}


function ModelTable({ models }: { models: ModelTokens[] }) {
  const totals = models.length > 1 ? kindTotals({ reported: true, models }) : null
  return (
    <div className="-mx-2 overflow-x-auto">
      <table data-testid="token-breakdown-table" className="w-full text-sm">
        <ModelTableHead models={models} withTotals={totals !== null} />
        <tbody>
          {CAP_KINDS.map((kind) => (
            <tr key={kind} data-testid={`token-row-${kind}`} className="border-t">
              <th scope="row" className="px-2 py-1.5 text-left font-normal text-muted-foreground">
                {KIND_LABELS[kind]}
              </th>
              {models.map((m) => <Cell key={m.model} value={m[kind]} note={detail(kind, m)} />)}
              {totals ? <Cell value={totals[kind]} /> : null}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}


/** Why there is no table: a turn that spent nothing, or one nobody measured. */
function NoTable({ measured }: { measured: boolean }) {
  return (
    <p
      data-testid="token-breakdown-unreported"
      className={cn('text-sm', measured ? 'text-muted-foreground' : 'text-amber-700 dark:text-amber-400')}
    >
      {measured
        ? 'This turn spent no tokens.'
        : "The agent's CLI did not report what this turn spent, so the task's totals do not count it."}
    </p>
  )
}


function TokenBreakdownHeader() {
  return (
    <DialogHeader>
      <DialogTitle className="flex items-center gap-2">
        <Gauge className="h-4 w-4 text-muted-foreground" />
        Turn tokens
      </DialogTitle>
      <DialogDescription>
        What this turn spent, by model, as the agent's CLI reported it.
      </DialogDescription>
    </DialogHeader>
  )
}


export function TokenBreakdownModal({ event, onClose }: TokenBreakdownModalProps) {
  if (!event) return null
  const tokens = event.tokens
  const measured = tokens?.reported === true

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent
        data-testid="token-breakdown-modal"
        className="max-h-[90dvh] overflow-y-auto sm:max-w-lg"
      >
        <TokenBreakdownHeader />

        {measured && tokens.models.length > 0
          ? <ModelTable models={tokens.models} />
          : <NoTable measured={measured} />}

        <DialogFooter className="items-center sm:justify-between">
          <span className="text-xs tabular-nums text-muted-foreground">
            {(event.duration_ms / 1000).toFixed(1)} s
          </span>
          <DialogClose asChild>
            <Button variant="outline" data-testid="token-breakdown-modal-close">Close</Button>
          </DialogClose>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
