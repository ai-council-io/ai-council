// The read-only "label — value" rows the forge settings show for what a person copies to the
// forge's side (an OAuth application's redirect URI and scopes, a GitHub App's Callback and
// Setup URLs).
// One component for both, so the two sections read the same way.

export function KeyValue({
  k,
  v,
  labelClassName = 'w-20',
}: {
  k: string
  v: React.ReactNode
  labelClassName?: string
}) {
  return (
    <div className="flex items-baseline gap-3 text-sm">
      <span
        className={`${labelClassName} shrink-0 font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/70`}
      >
        {k}
      </span>
      <span className="min-w-0 text-foreground">{v}</span>
    </div>
  )
}

/** Terms a person ticks or grants one by one (permissions, scopes): they wrap between terms, and
 *  inside one only when it alone is wider than the line (a phone) — `MonoValue` breaks anywhere,
 *  which suits an address and cuts "Write" in two on any screen. */
export function TermList({ terms }: { terms: readonly string[] }) {
  return (
    <span className="flex min-w-0 flex-wrap gap-x-3 gap-y-1">
      {terms.map((term) => (
        <code key={term} className="min-w-0 font-mono text-xs wrap-anywhere text-foreground/90">
          {term}
        </code>
      ))}
    </span>
  )
}

export function MonoValue({ children, testId }: { children: React.ReactNode; testId?: string }) {
  return (
    <code
      data-testid={testId}
      className="font-mono text-xs text-foreground/90 break-all select-all"
    >
      {children}
    </code>
  )
}
