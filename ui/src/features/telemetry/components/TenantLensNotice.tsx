import { Building2, Globe, EyeOff } from 'lucide-react'
import type { TenantLensResponse } from '../types/telemetry'

/**
 * Says which tenant lens the panels below were read through (AF-383).
 *
 * AF-85 decided the lens and left the screen silent about it: a platform admin
 * switches company here, nothing changes, and nothing explains why. Correct
 * behaviour with no word about itself reads to the operator as a broken
 * switcher — the same inversion this product forbids when an EMPTY result is
 * handed over as a fact about the subject, arriving instead as a capability
 * nobody is told about.
 *
 * The lens is not derived here from the user's role. It is whatever
 * `GET /telemetry/scope` reports the gateway RESOLVED, because "may this caller
 * span tenants" has one definition and a second copy of it would eventually
 * caption a lens the panels did not apply.
 */
export function TenantLensNotice({ lens }: Readonly<{ lens: TenantLensResponse }>) {
  const tone =
    lens.lens === 'refused'
      ? 'border-amber-500/40 bg-amber-500/5'
      : 'border-border bg-muted/30'

  let Icon = EyeOff
  if (lens.lens === 'installation') Icon = Globe
  else if (lens.lens === 'company') Icon = Building2

  return (
    <div className={`flex items-start gap-2.5 rounded-md border px-3 py-2 ${tone}`}>
      <Icon className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground" />
      <div className="min-w-0 text-xs">
        <span className="font-mono text-[10px] uppercase tracking-widest text-muted-foreground">
          Scope
        </span>
        {lens.lens === 'installation' && (
          <>
            <span className="ml-2 font-medium">Whole installation</span>
            <p className="mt-0.5 text-muted-foreground">
              Every company. Switching company does not narrow this page.
            </p>
          </>
        )}
        {lens.lens === 'company' && (
          <>
            <span className="ml-2 font-medium">Active company</span>
            {lens.company_id && (
              <span className="ml-2 font-mono text-[10px] text-muted-foreground">
                {lens.company_id}
              </span>
            )}
            <p className="mt-0.5 text-muted-foreground">
              Only this company&apos;s sessions and tool calls. Switch company to see another.
            </p>
          </>
        )}
        {lens.lens === 'refused' && (
          <>
            <span className="ml-2 font-medium text-amber-700 dark:text-amber-400">
              No company selected
            </span>
            <p className="mt-0.5 text-muted-foreground">
              Nothing is in scope, so the panels below are empty. Pick a company to see its
              telemetry — this is not a claim that the installation has none.
            </p>
          </>
        )}
      </div>
    </div>
  )
}
