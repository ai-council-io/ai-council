import { lazy, Suspense } from 'react'
import { Loader2 } from 'lucide-react'
import type { DiffPanelProps } from '../types/diff-data'
import { loadDiffPanel } from '../lib/load-diff-panel'

// The diff renderer — @git-diff-view and the syntax grammars it bundles — is the heaviest
// thing on the task page, and most visits never open the Files tab. So it is fetched on the
// first diff shown, not with the page (ADR-122). A chunk that fails to arrive (a tab left
// open across a deploy) reaches the route's error page, which names it as a new version.
const DiffPanel = lazy(() => loadDiffPanel().then((m) => ({ default: m.DiffPanel })))

export function LazyDiffPanel(props: DiffPanelProps) {
  return (
    <Suspense
      fallback={
        <div
          role="status"
          data-testid="diff-renderer-loading"
          className="flex items-center gap-2 px-3 py-2 font-mono text-[11px] text-muted-foreground"
        >
          <Loader2 className="h-3 w-3 animate-spin" /> loading diff renderer
        </div>
      }
    >
      <DiffPanel {...props} />
    </Suspense>
  )
}
