import { Activity, Loader2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { useConnectionCheck, type ConnectionCheck } from '../api/use-host-processes'

/**
 * «Check now» (RN-1.0): one real `claude -p` through the host agent-job-worker, answered inline.
 *
 * It spends one call of the installation's model, so it runs only when pressed — never on a timer,
 * and never on opening the page. It does not read Prometheus, so it stays usable when the rows
 * below cannot be drawn. A check that could not run (no worker took it, it outlived its minute) is
 * its own state with the server's sentence, never a blank where a verdict should be.
 */

type Shown = ConnectionCheck['verdict'] | 'not_run'

const RAIL: Record<Shown, string> = {
  answered: 'border-emerald-500/70',
  not_answered: 'border-destructive/55',
  // Amber, as on the rows above: neither a fault of the address nor a sign of health.
  account_limit: 'border-amber-500/70',
  not_run: 'border-amber-500/70',
}

const HEADLINE: Record<Shown, string> = {
  answered: 'The model answered',
  not_answered: 'The model did not answer',
  account_limit: 'The account is at its limit',
  not_run: 'The check could not run',
}

function Facts({ result }: { result: ConnectionCheck }) {
  return (
    <dl className="grid gap-x-6 gap-y-1 text-xs sm:grid-cols-[auto_1fr]">
      {result.answered_by.length > 0 && (
        <>
          <dt className="text-muted-foreground">Answered by</dt>
          <dd className="font-mono break-all">{result.answered_by.join(', ')}</dd>
        </>
      )}
      <dt className="text-muted-foreground">Address</dt>
      <dd className="font-mono break-all">{result.base_url || 'Anthropic (no ANTHROPIC_BASE_URL)'}</dd>
      <dt className="text-muted-foreground">CLI</dt>
      <dd className={cn('font-mono break-all', !result.cli_version && 'text-muted-foreground')}>
        {result.cli_version || result.cli_version_problem}
      </dd>
    </dl>
  )
}

function Outcome({ result }: { result: ConnectionCheck }) {
  return (
    <div className={cn('border-l-2 pl-5 py-3 space-y-2', RAIL[result.verdict])}>
      <p className="text-sm">
        <span className="font-semibold tracking-tight">{HEADLINE[result.verdict]}</span>
        {result.verdict === 'answered' && (
          <> in <span className="font-mono tabular-nums">{result.seconds.toFixed(1)} s</span></>
        )}{' '}
        through <span className="font-mono">{result.process}</span>.
      </p>
      {result.reason && (
        <p className="font-mono text-xs leading-relaxed break-words text-muted-foreground">{result.reason}</p>
      )}
      <Facts result={result} />
    </div>
  )
}

function NotRun({ error }: { error: unknown }) {
  return (
    <div className={cn('border-l-2 pl-5 py-3 space-y-1', RAIL.not_run)}>
      <p className="text-sm font-semibold tracking-tight">{HEADLINE.not_run}</p>
      <p className="font-mono text-xs leading-relaxed break-words text-muted-foreground">
        {extractApiError(error, 'The check request failed before the server answered.')}
      </p>
    </div>
  )
}

export function ConnectionCheckPanel() {
  const check = useConnectionCheck()
  const shown: Shown | undefined = check.error ? 'not_run' : check.data?.verdict
  return (
    <div data-testid="connection-check" data-verdict={check.isPending ? 'checking' : (shown ?? 'none')} className="space-y-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button size="sm" variant="outline" onClick={() => check.mutate()} disabled={check.isPending}>
          {check.isPending ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Activity className="h-3.5 w-3.5" />}
          {check.isPending ? 'Checking…' : 'Check now'}
        </Button>
        <p className="text-xs text-muted-foreground">
          {check.isPending
            ? 'Asking the model through agent-job-worker — up to a minute.'
            : 'Asks the model once through agent-job-worker: one real call on this installation’s account.'}
        </p>
      </div>
      {!check.isPending && shown === 'not_run' && <NotRun error={check.error} />}
      {!check.isPending && check.data && shown !== 'not_run' && <Outcome result={check.data} />}
    </div>
  )
}
