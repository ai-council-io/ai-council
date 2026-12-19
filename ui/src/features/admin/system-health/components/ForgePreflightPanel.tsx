import { useMutation } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { apiClient } from '@/lib/api-client'

const advice: Record<string, string> = {
  allowed: 'Allowed by policy',
  internal: 'Internal address. Explicit permission required.',
  metadata: 'Cloud metadata is always blocked. Correct the destination.',
  dns_temporary: 'DNS is temporarily unavailable. Retry later.',
  dns_invalid: 'No usable DNS answer. Check the hostname and DNS.',
  invalid_address: 'A saved address is missing or invalid. Review forge settings.',
  invalid_configuration: 'Check the provider and configured web and API addresses.',
  legacy_gitlab: 'The legacy GitLab configuration still needs migration.',
  inventory_incomplete: 'The address list was interrupted. Retry the check.',
  inventory_limit: 'The address list exceeded the check limit.',
  timeout: 'The check timed out. Check DNS and retry.',
}

interface Report {
  checked_at: string
  complete: boolean
  issues: string[]
  checks: { provider: string; role: string; host: string; verdict: string; refused_ip: string }[]
}

function byHost(checks: Report['checks']) {
  const groups = new Map<string, Report['checks'][number]>()
  for (const check of checks) {
    const key = [check.provider, check.host, check.verdict].join('/')
    const existing = groups.get(key)
    groups.set(key, existing ? { ...check, role: existing.role + ' + ' + check.role } : check)
  }
  return [...groups.values()].sort((a, b) => Number(a.verdict === 'allowed') - Number(b.verdict === 'allowed'))
}

function Results({ report }: { report: Report }) {
  const blocked = report.checks.some(row => row.verdict === 'internal' || row.verdict === 'metadata')
  return (
    <div className="space-y-3 text-sm" role="status">
      <p className="font-medium">
        {report.complete ? 'Check complete' : 'Incomplete check'} · {new Date(report.checked_at).toLocaleString()}
        {blocked && <span className="text-destructive"> · Blocked destinations</span>}
      </p>
      {report.issues.map(issue => <p key={issue}>{advice[issue] ?? issue}</p>)}
      {report.complete && !report.checks.length && <p>No saved user forge addresses.</p>}
      {report.checks.some(row => row.verdict === 'internal') && (
        <p className="border-l-2 border-amber-500 pl-3">
          Add only trusted hosts to <code className="break-all">AI_COUNCIL_OUTBOUND_ALLOWED_INTERNAL</code>.
          This also affects ticketing. Recreate forge-service and check again.
        </p>
      )}
      <ul className="max-h-96 divide-y overflow-auto">
        {byHost(report.checks).map(({ provider, role, host, verdict, refused_ip }) => (
          <li key={[provider, role, host].join('/')} className="grid gap-1 py-2 sm:grid-cols-2 sm:gap-4">
            <div className="min-w-0">
              <span className="text-xs text-muted-foreground">{provider} · {role.toUpperCase()}</span>
              <p className="break-all font-mono">{host}{refused_ip && ' → ' + refused_ip}</p>
            </div>
            <p className="break-words [overflow-wrap:anywhere]">{advice[verdict] ?? verdict}</p>
          </li>
        ))}
      </ul>
    </div>
  )
}

export function ForgePreflightPanel() {
  const check = useMutation({
    mutationFn: async () => (await apiClient.post<Report>('/admin/system-health/forge-destinations')).data,
  })
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Check saved web and API hosts across all companies against DNS and the current outbound policy.
        This does not contact forges or test TLS, proxies or tokens.
      </p>
      <Button variant="outline" disabled={check.isPending} onClick={() => check.mutate()}>
        <RefreshCw className={check.isPending ? 'animate-spin' : ''} />
        {check.isPending ? 'Checking…' : check.isIdle ? 'Check forge hosts' : 'Check again'}
      </Button>
      {check.isError && <p role="alert">Could not check forge destinations. Retry later.</p>}
      {check.data && <Results report={check.data} />}
    </div>
  )
}
