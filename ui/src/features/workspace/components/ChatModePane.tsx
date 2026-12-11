import { useMemo } from 'react'
import type { TaskTokenSummary } from '@/types/api'
import { activityLabel, deriveTurnActivity } from '../lib/turn-activity'
import { ChatStream } from './ChatStream'
import { ChatInputArea } from './ChatInputArea'
import type {
  PermissionResolutions,
  QuestionResolutions,
} from './ChatStream'
import type { ChatEvent } from '../types/chat-events'
import type { TurnPhase } from '../stores/chat-store'
import type { SendResult } from '@/lib/send-result'


// --------------------------------------------------------------------------- #
// ChatModePane — full-height chat surface for the redesigned task page.     #
// Same internals as the legacy ChatPane (ChatStream + ChatInputArea), but   #
// without the local header strip — the WorkModeTabs above already supply   #
// the operator-console context label.                                      #
// --------------------------------------------------------------------------- #


export interface ChatModePaneProps {
  taskId?: string
  events?: ChatEvent[]
  isStreaming?: boolean
  turnPhase?: TurnPhase
  /** See ChatStream: a running phase without a started runner is a queued
   *  message, not a working agent. */
  turnStarted?: boolean
  onJumpToDiff?: (toolCallId: string) => void
  onAnswerPermission?: (requestId: string, decision: 'allow' | 'deny') => void
  onAnswerQuestion?: (questionId: string, answer: string) => void
  permissionResolutions?: PermissionResolutions
  questionResolutions?: QuestionResolutions
  /** Reports whether the server took the message — see ChatInputAreaProps. */
  onSendMessage?: (
    message: string, attachmentPaths: string[],
  ) => Promise<SendResult> | void
  onStop?: () => void
  inputDisabled?: boolean
  /** What the task's turns spent and its token limits — see ChatStream. */
  tokenSummary?: TaskTokenSummary
  /** Transcript paging — see ChatStream. The chat opens on the tail and
   *  reaches the rest by scrolling up; without these the window is silent
   *  about everything it is not showing. */
  hasMoreBefore?: boolean
  totalCount?: number
  onLoadEarlier?: () => void
}


export function ChatModePane({
  taskId = '',
  events = [],
  isStreaming = false,
  onSendMessage,
  onStop,
  inputDisabled = false,
  ...stream
}: ChatModePaneProps) {
  // The composer's header names who is working — the same reading the
  // transcript's activity line makes from the same rows.
  const { turnPhase, turnStarted } = stream
  const running = turnPhase !== undefined ? turnPhase === 'running' : isStreaming
  const activity = useMemo(
    () => deriveTurnActivity(events, running, turnStarted !== false),
    [events, running, turnStarted],
  )
  return (
    <div
      data-testid="chat-mode-pane"
      className="h-full flex flex-col overflow-hidden bg-background"
    >
      <div className="flex-1 min-h-0 overflow-hidden">
        <ChatStream events={events} isStreaming={isStreaming} {...stream} />
      </div>
      <ChatInputArea
        taskId={taskId}
        isStreaming={isStreaming}
        workingLabel={activity ? activityLabel(activity) : undefined}
        disabled={inputDisabled}
        onSendMessage={onSendMessage}
        onStop={onStop}
      />
    </div>
  )
}


export default ChatModePane
