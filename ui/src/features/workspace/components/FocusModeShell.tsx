import { useEffect } from 'react'
import { Link as RouterLink } from 'react-router'
import { ArrowLeft, GitBranch, Minimize2 } from 'lucide-react'
import { Button } from '@/components/ui/button'


// --------------------------------------------------------------------------- #
// FocusModeShell — minimal mini-bar that replaces the page chrome when the  #
// user opts into focused chat mode. The chat body fills almost the full      #
// viewport (~96% on a 1080p screen) so long agent streams read like a real  #
// conversation, not a side-panel preview.                                    #
//                                                                             #
// Bar contents (left → right):                                                #
//   ← Tasks  project  ⎇ branch                              [Exit focus]     #
//                                                                             #
// Exit triggers:                                                              #
//   • clicking the "Exit focus" button                                        #
//   • pressing Esc anywhere (window-level keydown listener, cleaned up on   #
//     unmount)                                                                #
// --------------------------------------------------------------------------- #


export interface FocusModeShellProps {
  projectLabel: string
  branch: string
  onExit: () => void
}


export function FocusModeShell({
  projectLabel,
  branch,
  onExit,
}: FocusModeShellProps) {
  // Esc key — global listener so the user can bail without aiming. We
  // skip the listener if the user is mid-typing in a textarea/input;
  // the chat input takes priority and the user expects Esc to clear
  // composition there. Letting it bubble back here would close focus
  // mode unintentionally on every Escape-press.
  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (e.key !== 'Escape') return
      const target = e.target
      if (target instanceof HTMLElement) {
        const tag = target.tagName
        if (tag === 'INPUT' || tag === 'TEXTAREA' || target.isContentEditable) {
          return
        }
      }
      onExit()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [onExit])

  return (
    <header
      data-testid="focus-mode-shell"
      className="sticky top-0 z-10 shrink-0 border-b bg-background/95 backdrop-blur-sm"
    >
      <div className="flex items-center justify-between gap-3 px-4 py-1.5">
        <div className="flex min-w-0 items-center gap-2 text-sm">
          <RouterLink
            to="/workspace"
            aria-label="Back to tasks"
            className="inline-flex shrink-0 items-center gap-1 text-muted-foreground transition-colors hover:text-foreground"
          >
            <ArrowLeft aria-hidden="true" className="h-4 w-4" />
            <span className="hidden sm:inline">Tasks</span>
          </RouterLink>
          <span className="min-w-0 truncate font-medium">{projectLabel}</span>
          <GitBranch aria-hidden="true" className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
          <code className="min-w-0 truncate font-mono text-xs text-muted-foreground">{branch}</code>
        </div>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          data-testid="focus-mode-exit-btn"
          onClick={onExit}
          aria-label="Exit focus mode"
          title="Exit focus mode (Esc)"
          className="h-8 shrink-0 gap-1.5 px-2"
        >
          <Minimize2 className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Exit focus</span>
        </Button>
      </div>
    </header>
  )
}


export default FocusModeShell
