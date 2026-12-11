import { Button } from '@/components/ui/button'
import { StatusDot } from './forge-row-parts'

function LedgerMark({ active, label }: { active: boolean; label: string }) {
  return (
    <span className="flex items-center gap-2">
      <StatusDot active={active} />
      <span className="text-muted-foreground">{label}</span>
    </span>
  )
}

export interface ManifestCounts {
  /** The forges the server says this installation connects (ADR-230). */
  named: ReadonlySet<string>
  githubInstalls: number
  /** The forges only this build's UI extension draws, each with whether the person connected it. */
  extraForges: readonly { provider: string; connected: boolean }[]
}

// Ledger strip: the total, then a mark per forge this installation connects.
function ManifestLedger({ named, githubInstalls, extraForges }: ManifestCounts) {
  const total =
    (named.has('github') ? githubInstalls : 0) +
    extraForges.filter((forge) => forge.connected).length
  return (
    <div className="mt-6 flex items-center gap-x-6 gap-y-2 text-xs font-mono uppercase tracking-[0.18em] flex-wrap border-t border-b border-border/60 py-3">
      <span className="flex items-center gap-2">
        <span className="text-muted-foreground/60">total</span>
        <span className="tabular-nums text-foreground">{String(total).padStart(2, '0')}</span>
      </span>
      <span className="text-muted-foreground/30">·</span>
      {named.has('github') && <LedgerMark active={githubInstalls > 0} label={`github · ${githubInstalls}`} />}
      {extraForges.map((forge) => (
        <LedgerMark key={forge.provider} active={forge.connected} label={forge.provider} />
      ))}
    </div>
  )
}

/** The page's title, its lede and its ledger. */
export function ForgesManifestHeader(counts: ManifestCounts) {
  return (
    <header className="mb-10">
      <div className="flex items-baseline gap-4 mb-3">
        <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
          settings
        </span>
        <span className="text-muted-foreground/30">/</span>
        <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
          git-forges
        </span>
      </div>

      <h1 className="text-4xl font-semibold tracking-tight leading-[1.05]">
        Forge access manifest
      </h1>

      <p className="mt-4 max-w-2xl text-sm text-muted-foreground leading-relaxed">
        Credentials AI Council keeps on your behalf to clone, poll, and push
        code. Tokens are encrypted at rest, minted on demand, never shown to
        the model.
      </p>

      <ManifestLedger {...counts} />
    </header>
  )
}

/** What the page says when the server did not name the forges this installation connects:
 *  no card is drawn, since a card for a forge the build lacks would offer what it cannot do. */
export function ForgesUnknown({ onRetry }: { onRetry: () => void }) {
  return (
    <div role="alert" className="mb-8 border border-destructive/40 bg-destructive/5 p-4 rounded-sm">
      <p className="text-sm">Could not learn which forges this installation connects.</p>
      <Button
        variant="outline"
        size="sm"
        className="mt-3 font-mono text-[11px] uppercase tracking-[0.18em]"
        onClick={onRetry}
      >
        retry
      </Button>
    </div>
  )
}
