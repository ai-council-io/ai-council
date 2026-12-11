import { CircleSlash } from 'lucide-react'
import {
  useResponseFidelity,
  type RouteFidelity,
} from '../api/use-response-fidelity'
import { fidelityOf, type Fidelity } from '../lib/section-verdicts'

// --------------------------------------------------------------------------- #
// What the runtime field-loss detector has observed.                           #
//                                                                              #
// `response_model` is a FILTER: pydantic drops a key the handler returned with  #
// no error and no failing test. That hop has eaten four fields here, and        #
// has_more is the one that made list_knowledge print "2 of 6" with no way to    #
// ask for the rest. The detector has watched for it since 2026-08-25 — into a   #
// container log with no reader, which is why this section exists.               #
//                                                                              #
// THE ONE THING THIS SECTION MUST NOT DO is answer "no keys are being dropped"  #
// when nothing has been inspected. Zero drops over zero responses is not a      #
// small number, it is not a number — so UNMEASURED is a first-class state here, #
// exactly as UNKNOWN is for the watchdog above.                                 #
//                                                                              #
// Visual family: the operator manifest of this page — mono micro-labels,        #
// hairline rules, tabular numerals, a numbered section.                         #
// --------------------------------------------------------------------------- #

const FIDELITY_RAIL: Record<Fidelity, string> = {
  clean: 'border-emerald-500/70',
  dropping: 'border-destructive/55',
  // Amber, like the watchdog's unknown, and for the same reason: nothing has
  // been inspected. Green would claim a fidelity nobody measured; red would send
  // an admin hunting a fault that may not exist.
  unmeasured: 'border-amber-500/70',
  // Destructive, NOT amber: watching nothing is a defect in the wiring, not an
  // unknown to wait out. Amber here would file a broken install under the same
  // colour as a young process, which is the whole distinction this state adds.
  uninstalled: 'border-destructive/55',
}

/**
 * A rate over an empty denominator renders as an em dash, never as a percentage
 * and never as zero. This is the whole point of the section and the one line
 * most likely to be "simplified" later.
 */
function dropRate(route: RouteFidelity): string {
  if (route.observed === 0) return '—'
  return `${route.dropped_responses}/${route.observed}`
}

function RouteRow({ route }: { route: RouteFidelity }) {
  const dropping = route.dropped_responses > 0
  return (
    <div
      className={`border-l-2 pl-5 py-4 ${
        dropping ? 'border-destructive/55' : 'border-border/50'
      }`}
    >
      <div className="flex items-baseline gap-3 flex-wrap">
        <span className="font-mono text-xs tabular-nums text-muted-foreground/70">
          {dropRate(route)}
        </span>
        <span className="font-mono text-sm break-all">{route.path}</span>
      </div>
      {dropping && route.dropped_keys.length > 0 && (
        <p className="mt-2 text-sm leading-relaxed">
          <span className="text-muted-foreground">drops </span>
          {route.dropped_keys.map((key, i) => (
            <span key={key}>
              {i > 0 && <span className="text-muted-foreground">, </span>}
              <code className="font-mono text-destructive">{key}</code>
            </span>
          ))}
          <span className="text-muted-foreground">
            {' '}— the model declares{' '}
            <span className="tabular-nums">{route.declared_fields}</span> field
            {route.declared_fields === 1 ? '' : 's'}.
          </span>
        </p>
      )}
      {route.deliberate_keys.length > 0 && (
        <p className="mt-2 text-sm leading-relaxed text-muted-foreground">
          also drops{' '}
          {route.deliberate_keys.map((key, i) => (
            <span key={key}>
              {i > 0 && ', '}
              <code className="font-mono text-foreground/70">{key}</code>
            </span>
          ))}
          {' '}on purpose — declared in the gateway&apos;s{' '}
          <span className="font-mono text-xs">_DELIBERATE_DROPS</span>, where the
          reason is written beside the key.
        </p>
      )}
    </div>
  )
}

export function ResponseFidelitySection() {
  const { data, isError } = useResponseFidelity()

  if (isError) {
    return (
      <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
        <div className="flex items-center gap-2 font-semibold tracking-tight">
          <CircleSlash className="h-4 w-4 text-amber-500" />
          Fidelity could not be read
        </div>
        <p className="text-sm text-muted-foreground leading-relaxed">
          The gateway did not answer for this section, so it reports nothing about
          field loss — not that there is none.
        </p>
      </div>
    )
  }

  if (!data) return null

  // `uninstalled` is checked FIRST and keyed on `routes_watched`, not on
  // traffic. Watching nothing and being unread are different facts, and the
  // sentence below used to give them one cause ("none of them has answered a
  // request") — which is this module's own failure class, one layer up: a
  // collapsed walk reports 0 and reads as a healthy install doing nothing.
  // The route also defaults to 0 when `create_app` never called the installer
  // (`getattr(app.state, "response_fidelity_routes", 0)`), so a wiring that
  // silently vanished lands here too.
  const fidelity = fidelityOf(data)

  const dropping = data.routes.filter((r) => r.dropped_responses > 0)
  // Rendered separately rather than folded in: a settled drop is not a defect,
  // and leaving it out entirely would make the decision invisible on the one
  // page that reports this class of loss. A route that never appears here is an
  // entry nothing has exercised — visibly stale rather than silently protecting
  // nothing.
  const settled = data.routes.filter(
    (r) => r.dropped_responses === 0 && r.deliberate_keys.length > 0,
  )

  return (
    <div className="space-y-5">
      <div className="flex items-baseline gap-6 font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70 flex-wrap">
        <span>
          watched <span className="tabular-nums text-foreground">{data.routes_watched}</span>
        </span>
        {/* The population that can EVER report, which is not the watched one.
            Shown next to it rather than instead of it: the gap is the fact. */}
        <span>
          can report{' '}
          <span className="tabular-nums text-foreground">{data.routes_observable}</span>
        </span>
        <span>
          observed{' '}
          <span className="tabular-nums text-foreground">{data.routes_observed}</span>
        </span>
        <span>
          responses{' '}
          <span className="tabular-nums text-foreground">
            {data.responses_observed === 0 ? '—' : data.responses_observed}
          </span>
        </span>
        <span
          className={
            fidelity === 'clean'
              ? 'text-emerald-500'
              : fidelity === 'dropping'
                ? 'text-destructive'
                : 'text-amber-500'
          }
        >
          {fidelity === 'unmeasured'
            ? '○ unmeasured'
            : fidelity === 'clean'
              ? '● no drops seen'
              : '● dropping'}
        </span>
      </div>

      <div className={`border-l-2 ${FIDELITY_RAIL[fidelity]} pl-5 py-4 space-y-3`}>
        {/* UNMEASURED first: it is the state that must never be mistaken for the
            other two, and reading order is part of that. */}
        {fidelity === 'uninstalled' && (
          <>
            <div className="flex items-center gap-2 font-semibold tracking-tight">
              <CircleSlash className="h-4 w-4 text-destructive" />
              The detector is not installed — this is a defect, not quiet traffic
            </div>
            <p className="text-sm text-muted-foreground leading-relaxed">
              It wrapped{' '}
              <span className="tabular-nums text-foreground">0</span> routes, so
              nothing on this page could ever move. That is not the same sentence
              as &ldquo;nobody has called anything yet&rdquo;, and until now the
              two rendered alike. Two ways to reach it, both named in the
              detector&apos;s own docstring: the route walk collapsed (a reader of{' '}
              <span className="font-mono text-xs">app.routes</span> alone finds the
              docs endpoints and nothing else), or{' '}
              <span className="font-mono text-xs">create_app</span> never called
              the installer — the route then answers{' '}
              <span className="font-mono text-xs">0</span> from a missing attribute
              without saying so.
            </p>
          </>
        )}

        {fidelity === 'unmeasured' && (
          <>
            <div className="flex items-center gap-2 font-semibold tracking-tight">
              <CircleSlash className="h-4 w-4 text-amber-500" />
              Nothing has been inspected yet — this section does not know anything
            </div>
            <p className="text-sm text-muted-foreground leading-relaxed">
              The detector is watching{' '}
              <span className="tabular-nums text-foreground">{data.routes_watched}</span>{' '}
              routes and none of them has answered a request since this gateway
              process started. That is not a report of fidelity; it is the absence
              of one.
            </p>
          </>
        )}

        {fidelity === 'clean' && (
          <>
            <div className="font-semibold tracking-tight">No dropped keys observed</div>
            <p className="text-sm text-muted-foreground leading-relaxed">
              Across{' '}
              <span className="tabular-nums text-foreground">{data.responses_observed}</span>{' '}
              responses on{' '}
              <span className="tabular-nums text-foreground">{data.routes_observed}</span>{' '}
              of the{' '}
              <span className="tabular-nums text-foreground">{data.routes_observable}</span>{' '}
              routes that can report, every key a handler returned was declared by
              its model. The{' '}
              <span className="tabular-nums text-foreground">
                {Math.max(data.routes_observable - data.routes_observed, 0)}
              </span>{' '}
              nobody has called are not covered by that sentence.
            </p>
          </>
        )}

        {fidelity === 'dropping' && (
          <>
            <div className="flex items-center gap-2 font-semibold tracking-tight">
              <span className="text-destructive">
                {data.routes_with_drops} route{data.routes_with_drops === 1 ? '' : 's'}{' '}
                dropping keys
              </span>
            </div>
            <p className="text-sm text-muted-foreground leading-relaxed">
              A drop is not automatically a bug — <code className="font-mono text-xs">response_model</code>{' '}
              is also the boundary that keeps internal fields off the wire. Each key
              below is an OPEN question: it either belongs to the caller, or it
              belongs inside. Once answered, a key moves to the settled list and
              stops counting here.
            </p>
          </>
        )}
      </div>

      {dropping.length > 0 && (
        <div className="space-y-1">
          {dropping.map((route) => (
            <RouteRow key={route.path} route={route} />
          ))}
        </div>
      )}

      {settled.length > 0 && (
        <div className="border-l border-border/50 pl-5 py-1 space-y-1">
          <div className="font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70">
            dropped on purpose
          </div>
          {settled.map((route) => (
            <p key={route.path} className="text-sm leading-relaxed">
              <span className="font-mono text-xs break-all">{route.path}</span>
              <span className="text-muted-foreground"> drops </span>
              {route.deliberate_keys.map((key, i) => (
                <span key={key}>
                  {i > 0 && <span className="text-muted-foreground">, </span>}
                  <code className="font-mono text-foreground/70">{key}</code>
                </span>
              ))}
              <span className="text-muted-foreground">
                {' '}— a decision, with its reason beside the key in the gateway.
              </span>
            </p>
          ))}
        </div>
      )}

      {/* The blind spot belongs where it is read. A reader who does not know the
          counters are per-process will read a small number as light traffic. */}
      <div className="border-l border-border/50 pl-5 space-y-3 text-sm text-muted-foreground leading-relaxed">
        <p>
          These counts are{' '}
          <span className="text-foreground">this gateway process&apos;s, since it
          started</span> — a restart sets them to zero, so a low count means a young
          process as often as it means quiet traffic. With more than one gateway
          replica you are reading whichever answered you.
        </p>
        <p>
          Only routes that were <span className="text-foreground">called</span> can
          appear. A watched route with no traffic is unmeasured, not faithful, and it
          is counted in <span className="font-mono text-xs">watched</span> but not in{' '}
          <span className="font-mono text-xs">observed</span> for exactly that reason.
        </p>
        <p>
          <span className="text-foreground">
            {Math.max(data.routes_watched - data.routes_observable, 0)} of the{' '}
            {data.routes_watched} watched routes can never report.
          </span>{' '}
          The detector compares keys, which needs a <code className="font-mono text-xs">dict</code>;
          those handlers return a pydantic model, so they are wrapped and mute no
          matter how much traffic they take. They are excluded from{' '}
          <span className="font-mono text-xs">can report</span> deliberately — counting
          them would put rows that cannot answer into the denominator, which is the
          very thing this panel exists to catch.
        </p>
        <p>
          <span className="text-foreground">
            A list response model is watched element by element.
          </span>{' '}
          Until 1 September 2026 it was not: a{' '}
          <code className="font-mono text-xs">list[Item]</code> model has no field list
          of its own, so those routes were skipped before they were wrapped — yet such
          a model filters keys on <em>every element</em> and can eat a field exactly
          like the rest. The detector now unwraps the element model and compares the
          union of the keys returned against it, which is what moved{' '}
          <span className="font-mono text-xs">watched</span> from 128 to 130:{' '}
          <span className="font-mono text-xs">/projects/&#123;id&#125;/fitness</span> and{' '}
          <span className="font-mono text-xs">/projects/&#123;id&#125;/patterns</span>.
        </p>
        <p>
          <span className="text-foreground">
            The limit moved rather than disappeared: an empty list is not counted.
          </span>{' '}
          A response of <span className="font-mono text-xs">[]</span> carries nothing to
          compare, and counting it would put a response with no evidence into the
          denominator — the same inversion the{' '}
          <span className="font-mono text-xs">can report</span> column exists to
          prevent. So a route that only ever answers empty stays{' '}
          <span className="font-mono text-xs">unmeasured</span>, which is the honest
          reading and not a clean one. That is not hypothetical here:{' '}
          <span className="font-mono text-xs">/projects/&#123;id&#125;/patterns</span>{' '}
          answered <span className="font-mono text-xs">[]</span> on every project on
          this install the day it was closed, so it cannot make this panel dirty.
        </p>
      </div>
    </div>
  )
}
