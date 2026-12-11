import { useEffect } from 'react'
import { Link, isRouteErrorResponse, useRouteError } from 'react-router'
import { AlertTriangle, Compass, RefreshCw } from 'lucide-react'
import { Button } from '@/components/ui/button'

/**
 * What React Router renders when a route fails.
 *
 * The previous `errorElement` was a React error boundary wrapping an empty div.
 * That could never work: a boundary shows its fallback only when *it* caught a
 * render error, but here the ROUTER caught the error and rendered the element,
 * so the boundary's state was clean and it dutifully rendered its child — the
 * empty div. Every route error (a 404, a thrown loader, a stale lazy chunk)
 * became a silent white page. Route errors are read with `useRouteError`.
 *
 * The three cases are genuinely different and get genuinely different copy:
 * a 404 is a wrong address, a failed chunk import is a stale tab after a
 * deploy, and everything else is a defect the user should be able to report.
 */

/** Chrome / Firefox / Safari wordings for a dynamic `import()` that 404'd. */
const CHUNK_LOAD_PATTERNS = [
  'failed to fetch dynamically imported module',
  'error loading dynamically imported module',
  'importing a module script failed',
]

function isChunkLoadError(error: unknown): boolean {
  const message = error instanceof Error ? error.message : String(error ?? '')
  const lowered = message.toLowerCase()
  return CHUNK_LOAD_PATTERNS.some((pattern) => lowered.includes(pattern))
}

function errorMessage(error: unknown): string {
  if (isRouteErrorResponse(error)) return error.statusText || `${error.status}`
  if (error instanceof Error) return error.message
  return 'No further detail is available.'
}

interface ErrorStateProps {
  icon: React.ReactNode
  title: string
  description: string
  actions?: React.ReactNode
  /**
   * `errorElement` replaces the whole dashboard shell, so it renders outside the
   * app's internal scroll container. `html`/`body` have `overflow: hidden`, so
   * this page must own its scroll or long content becomes unreachable.
   */
  standalone?: boolean
}

function ErrorState({ icon, title, description, actions, standalone }: ErrorStateProps) {
  return (
    <div
      className={
        standalone
          ? 'flex h-dvh flex-col items-center justify-center gap-4 overflow-y-auto p-8'
          : 'flex h-full flex-col items-center justify-center gap-4 py-16'
      }
    >
      <div className="text-muted-foreground opacity-50">{icon}</div>
      <div className="max-w-sm text-center">
        <h2 className="text-lg font-semibold">{title}</h2>
        <p className="mt-1 text-sm text-muted-foreground">{description}</p>
      </div>
      {actions && <div className="mt-2 flex gap-2">{actions}</div>}
    </div>
  )
}

function ReloadButton() {
  return (
    <Button size="sm" className="gap-2" onClick={() => window.location.reload()}>
      <RefreshCw className="h-4 w-4" />
      Reload
    </Button>
  )
}

function DashboardLink({ variant = 'outline' }: { variant?: 'default' | 'outline' }) {
  return (
    <Button asChild size="sm" variant={variant}>
      <Link to="/">Go to dashboard</Link>
    </Button>
  )
}

/** The not-found state, reachable both as a 404 route error and as a catch-all route. */
function NotFound({ standalone }: { standalone?: boolean }) {
  return (
    <ErrorState
      standalone={standalone}
      icon={<Compass className="h-12 w-12" />}
      title="Page not found"
      description="This address doesn't match anything in AI Council. It may have been renamed, or the project may have been deleted."
      actions={<DashboardLink variant="default" />}
    />
  )
}

/** Catch-all route: renders inside the dashboard shell, so navigation stays available. */
export function NotFoundPage() {
  return <NotFound />
}

export function RouteErrorPage() {
  const error = useRouteError()

  useEffect(() => {
    // Degrading to a generic screen without recording the cause is how a defect
    // becomes invisible. The router does not log for us.
    console.error('Route error:', error)
  }, [error])

  if (isRouteErrorResponse(error) && error.status === 404) {
    return <NotFound standalone />
  }

  if (isChunkLoadError(error)) {
    // Not a failure the user caused or can report: their tab is running a build
    // whose code-split chunks no longer exist on the server.
    return (
      <ErrorState
        standalone
        icon={<RefreshCw className="h-12 w-12" />}
        title="A new version is available"
        description="This tab is running an older build and can't load the rest of the page. Reload to pick up the new one."
        actions={<ReloadButton />}
      />
    )
  }

  return (
    <ErrorState
      standalone
      icon={<AlertTriangle className="h-12 w-12 text-destructive" />}
      title="Something went wrong"
      description={errorMessage(error)}
      actions={
        <>
          <ReloadButton />
          <DashboardLink />
        </>
      }
    />
  )
}
