import { AlertTriangle, CircleSlash } from 'lucide-react'

import type { SystemAlert, SystemHealthResponse } from '../api/use-system-health'
import { watchdogVerdict, type WatchdogVerdict } from '../lib/section-verdicts'

// --------------------------------------------------------------------------- #
// What the stack's own watchdog is saying, install-wide — the Alerts tab.      #
//                                                                              #
// The alert rules existed before this page and had no reader: prometheus.yml   #
// carries rule_files and no alerting section, so a firing rule lived at        #
// :9090/alerts and reached nobody. The admin-observability convention does not #
// accept that as a surface.                                                    #
//                                                                              #
// THE ONE THING THIS PANEL MUST NOT DO is answer "nothing is firing" when it   #
// could not ask. An unreachable watchdog and a quiet stack are the same empty  #
// list, and telling them apart is the entire reason the screen exists — so     #
// UNKNOWN is a first-class state here, not an error toast over a green page.   #
// --------------------------------------------------------------------------- #

const VERDICT_RAIL: Record<WatchdogVerdict, string> = {
  quiet: 'border-emerald-500/70',
  alerting: 'border-destructive/55',
  // Deliberately neither: an unknown watchdog is not healthy and is not a fault
  // of the stack. Painting it green hides an outage; painting it red sends the
  // admin hunting a service failure that may not exist.
  unknown: 'border-amber-500/70',
}

function severityTone(severity: string): string {
  return severity === 'critical' ? 'text-destructive' : 'text-amber-500'
}

function AlertRow({ alert }: { alert: SystemAlert }) {
  return (
    <div
      className={`border-l-2 pl-5 py-4 ${
        alert.severity === 'critical' ? 'border-destructive/55' : 'border-amber-500/70'
      }`}
    >
      <div className="flex items-baseline gap-3 flex-wrap">
        <span className="font-mono text-xs text-muted-foreground/70">{alert.state}</span>
        <span className={`font-mono text-xs ${severityTone(alert.severity)}`}>{alert.severity}</span>
        <span className="font-semibold tracking-tight">{alert.name}</span>
        {alert.target && <span className="font-mono text-xs text-muted-foreground">{alert.target}</span>}
      </div>
      {alert.summary && <p className="mt-2 text-sm">{alert.summary}</p>}
      {/* The rule's own words. A name with no next step sends the reader to a
          container log, which is what this page replaces. */}
      {alert.description && (
        <p className="mt-2 text-sm text-muted-foreground leading-relaxed">{alert.description}</p>
      )}
    </div>
  )
}

function Unknown({ reason }: { reason: string }) {
  return (
    <>
      <div className="flex items-center gap-2 font-semibold tracking-tight">
        <CircleSlash className="h-4 w-4 shrink-0 text-amber-500" />
        The watchdog did not answer — this page does not know anything
      </div>
      <p className="text-sm text-muted-foreground leading-relaxed">
        Prometheus could not be reached, so the empty list below is NOT the statement that
        nothing is wrong. Until it answers, this tab reports nothing about the stack at all.
      </p>
      <p className="font-mono text-xs text-muted-foreground/80 break-all">{reason}</p>
    </>
  )
}

function Quiet({ watched }: { watched: number }) {
  return (
    <>
      <div className="font-semibold tracking-tight">Nothing is firing</div>
      <p className="text-sm text-muted-foreground leading-relaxed">
        Every rule evaluated and none matched, across the{' '}
        <span className="tabular-nums">{watched}</span> targets Prometheus scrapes.
      </p>
    </>
  )
}

function NotRead() {
  return (
    <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
      <div className="flex items-center gap-2 font-semibold tracking-tight">
        <CircleSlash className="h-4 w-4 shrink-0 text-amber-500" />
        The watchdog report could not be loaded
      </div>
      <p className="text-sm text-muted-foreground leading-relaxed">
        The request to the gateway failed, so nothing here is a statement about the stack. The
        other tabs read their own reports and are not affected. Reload; if it persists, the
        gateway itself is the thing to look at.
      </p>
    </div>
  )
}

function Firing({ alerts }: { alerts: SystemAlert[] }) {
  return (
    <div className="flex items-center gap-2 font-semibold tracking-tight">
      <AlertTriangle className="h-4 w-4 shrink-0 text-destructive" />
      {alerts.length} alert{alerts.length === 1 ? '' : 's'} active
    </div>
  )
}

export function WatchdogPanel({ data, isError }: { data?: SystemHealthResponse; isError: boolean }) {
  if (!data) return isError ? <NotRead /> : <p className="text-sm text-muted-foreground">Asking Prometheus…</p>
  const verdict = watchdogVerdict(data)
  return (
    <section className="space-y-5">
      <div className={`border-l-2 ${VERDICT_RAIL[verdict]} pl-5 py-4 space-y-3`}>
        {/* UNKNOWN first: it is the state that must never be mistaken for the other two. */}
        {!data.reachable && <Unknown reason={data.unreachable_reason} />}
        {verdict === 'quiet' && <Quiet watched={data.targets_up + data.targets_down} />}
        {verdict === 'alerting' && <Firing alerts={data.alerts} />}
      </div>
      {data.alerts.length > 0 && (
        <div className="space-y-1">
          {data.alerts.map((alert) => (
            <AlertRow key={`${alert.name}:${alert.target}:${alert.active_since}`} alert={alert} />
          ))}
        </div>
      )}
    </section>
  )
}
