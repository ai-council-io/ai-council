import { Maximize2 } from 'lucide-react'
import type { TaskMode } from '@/stores/workspace-store'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'


// --------------------------------------------------------------------------- #
// WorkModeTabs — the switch between the task's four work modes, in the look  #
// of the app's Tabs (a muted track, the active tab raised). On a narrow      #
// screen the track scrolls inside its own strip — the tabs keep their width  #
// (`shrink-0`) rather than breaking a label over three lines, and the page   #
// never scrolls sideways.                                                    #
//                                                                             #
// Right side: the chat connection state (always) and the focus-mode toggle   #
// (chat mode only). Their words hide on a phone; the dot and icon stay.      #
// --------------------------------------------------------------------------- #


export type WsState = 'connected' | 'reconnecting' | 'lost' | 'idle'

/** What the dev-server tab marks: a server starting, running, or crashed. */
export type DevServerPip = 'starting' | 'running' | 'crashed'


export interface WorkModeTabsProps {
  mode: TaskMode
  onModeChange: (mode: TaskMode) => void
  wsState: WsState
  devServerPip?: DevServerPip
  /** Render the focus-mode toggle (chat mode only). */
  onEnterFocus?: () => void
}


const MODES: { mode: TaskMode; label: string; testid: string }[] = [
  { mode: 'chat', label: 'Chat', testid: 'work-mode-tab-chat' },
  { mode: 'files', label: 'Files & commit', testid: 'work-mode-tab-files' },
  { mode: 'devserver', label: 'Dev server', testid: 'work-mode-tab-devserver' },
  { mode: 'quality', label: 'Quality', testid: 'work-mode-tab-quality' },
]


const PIP: Record<DevServerPip, { cls: string; title: string }> = {
  starting: { cls: 'bg-amber-500 animate-pulse', title: 'Dev server starting' },
  running: { cls: 'bg-emerald-500', title: 'Dev server running' },
  crashed: { cls: 'bg-destructive', title: 'Dev server crashed' },
}


export function WorkModeTabs({
  mode,
  onModeChange,
  wsState,
  devServerPip,
  onEnterFocus,
}: WorkModeTabsProps) {
  return (
    <div
      data-testid="work-mode-tabs"
      className="flex shrink-0 items-center justify-between gap-3 border-b px-4 py-2 sm:px-6"
    >
      <div
        role="tablist"
        aria-label="Work mode"
        className="relative inline-flex h-9 min-w-0 max-w-full items-center overflow-x-auto rounded-lg bg-muted p-1 text-muted-foreground [scrollbar-width:none]"
      >
        {MODES.map((m) => {
          const active = mode === m.mode
          const pip = m.mode === 'devserver' && devServerPip ? PIP[devServerPip] : null
          return (
            <button
              key={m.mode}
              type="button"
              role="tab"
              data-testid={m.testid}
              data-state={active ? 'active' : 'inactive'}
              aria-selected={active}
              onClick={() => onModeChange(m.mode)}
              className={cn(
                'inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-1 text-sm font-medium transition-all',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                active ? 'bg-background text-foreground shadow' : 'hover:text-foreground',
              )}
            >
              {m.label}
              {pip && (
                <span
                  data-testid={`${m.testid}-pip`}
                  data-state={devServerPip}
                  role="img"
                  aria-label={pip.title}
                  title={pip.title}
                  className={cn('h-1.5 w-1.5 shrink-0 rounded-full', pip.cls)}
                />
              )}
            </button>
          )
        })}
      </div>

      <div className="flex shrink-0 items-center gap-2">
        <ConnectionState state={wsState} />
        {mode === 'chat' && onEnterFocus && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            data-testid="work-mode-focus-btn"
            onClick={onEnterFocus}
            aria-label="Enter focus mode"
            title="Focus on the chat"
            className="h-8 gap-1.5 px-2"
          >
            <Maximize2 className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">Focus</span>
          </Button>
        )}
      </div>
    </div>
  )
}


const CONNECTION: Record<Exclude<WsState, 'idle'>, { label: string; dot: string; text: string; testid: string }> = {
  connected: {
    label: 'Live',
    dot: 'bg-emerald-500',
    text: 'text-emerald-700 dark:text-emerald-400',
    testid: 'task-ws-status-live',
  },
  reconnecting: {
    label: 'Reconnecting…',
    dot: 'bg-amber-500 animate-pulse',
    text: 'text-amber-700 dark:text-amber-400',
    testid: 'task-ws-status-reconnecting',
  },
  lost: {
    label: 'Connection lost',
    dot: 'bg-destructive',
    text: 'text-destructive',
    testid: 'task-ws-status-lost',
  },
}


function ConnectionState({ state }: { state: WsState }) {
  if (state === 'idle') return null
  const c = CONNECTION[state]
  return (
    <span
      data-testid={c.testid}
      title={`Chat connection: ${c.label}`}
      className={cn('inline-flex items-center gap-1.5 text-xs font-medium', c.text)}
    >
      <span aria-hidden="true" className={cn('inline-block h-2 w-2 shrink-0 rounded-full', c.dot)} />
      <span className="sr-only sm:not-sr-only">{c.label}</span>
    </span>
  )
}


export default WorkModeTabs
