import { Sparkles, WifiOff } from 'lucide-react'
import type { RateLimitStatus } from '../api/use-claude-ws'
import { shouldShowRateLimitBanner } from '../lib/rate-limit-banner'
import { RateLimitBanner } from './RateLimitBanner'

interface ChatBannersProps {
  fatalError: { message: string; code: string } | null
  isConnected: boolean
  error: string | null
  rateLimit: RateLimitStatus | null
  warnings: Array<{ message: string; code: string }>
  onRetry: () => void
  onRunAnalysis: () => void
  onDismissWarning: (code: string) => void
  onDismissRateLimit: () => void
}

/** What stands between the person and the conversation right now — above the transcript. */
export function ChatBanners({
  fatalError, isConnected, error, rateLimit, warnings,
  onRetry, onRunAnalysis, onDismissWarning, onDismissRateLimit,
}: Readonly<ChatBannersProps>) {
  return (
    <>
      <ConnectionBanner fatalError={fatalError} isConnected={isConnected} onRetry={onRetry} onRunAnalysis={onRunAnalysis} />
      {error && (
        <div className="border-b bg-yellow-500/10 px-4 py-2 text-sm text-yellow-700 dark:text-yellow-400">
          {error}
        </div>
      )}
      {shouldShowRateLimitBanner(rateLimit) && rateLimit && (
        <RateLimitBanner status={rateLimit} onDismiss={onDismissRateLimit} />
      )}
      {warnings.map((w) => <WarningBanner key={w.code} warning={w} onDismiss={onDismissWarning} />)}
    </>
  )
}

function WarningBanner({
  warning, onDismiss,
}: Readonly<{ warning: { message: string; code: string }; onDismiss: (code: string) => void }>) {
  return (
    <div className="flex items-start justify-between gap-2 border-b bg-amber-500/10 px-4 py-2 text-sm text-amber-800 dark:text-amber-300">
      <span>{warning.message}</span>
      <button
        type="button"
        onClick={() => onDismiss(warning.code)}
        className="shrink-0 text-xs underline opacity-80 hover:opacity-100"
      >
        dismiss
      </button>
    </div>
  )
}

type ConnectionProps = Pick<ChatBannersProps, 'fatalError' | 'isConnected' | 'onRetry' | 'onRunAnalysis'>

function ConnectionBanner({ fatalError, isConnected, onRetry, onRunAnalysis }: Readonly<ConnectionProps>) {
  if (fatalError?.code === 'needs_analysis') return <NeedsAnalysisBanner message={fatalError.message} onRunAnalysis={onRunAnalysis} />
  if (fatalError) return <FatalBanner fatalError={fatalError} onRetry={onRetry} />
  if (isConnected) return null
  return (
    <div className="flex items-center gap-2 border-b bg-destructive/10 px-4 py-2 text-sm text-destructive">
      <WifiOff className="h-4 w-4" />
      Claude Code bridge unavailable — reconnecting...
    </div>
  )
}

/** Not an error — the forge project just has no code or knowledge yet: point at analysis, not "Retry". */
function NeedsAnalysisBanner({ message, onRunAnalysis }: Readonly<{ message: string; onRunAnalysis: () => void }>) {
  return (
    <div className="flex items-start justify-between gap-3 border-b bg-primary/5 px-4 py-3 text-sm">
      <div className="flex items-start gap-2">
        <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
        <div>
          <div className="font-medium">AI Chat needs analysis first</div>
          <div className="text-xs text-muted-foreground">{message}</div>
        </div>
      </div>
      <button
        type="button"
        onClick={onRunAnalysis}
        className="shrink-0 rounded bg-primary px-3 py-1 text-xs font-medium text-primary-foreground hover:bg-primary/90"
      >
        Run analysis
      </button>
    </div>
  )
}

function FatalBanner({
  fatalError, onRetry,
}: Readonly<{ fatalError: { message: string; code: string }; onRetry: () => void }>) {
  return (
    <div className="flex items-start justify-between gap-3 border-b bg-destructive/10 px-4 py-2 text-sm text-destructive">
      <div className="flex items-start gap-2">
        <WifiOff className="mt-0.5 h-4 w-4 shrink-0" />
        <div>
          <div className="font-medium">{fatalError.message}</div>
          <div className="text-xs opacity-70">Code: {fatalError.code}</div>
        </div>
      </div>
      <button
        type="button"
        onClick={onRetry}
        className="shrink-0 rounded border border-destructive/40 px-2 py-1 text-xs font-medium hover:bg-destructive/20"
      >
        Retry
      </button>
    </div>
  )
}
