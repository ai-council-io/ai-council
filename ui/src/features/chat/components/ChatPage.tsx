import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useNavigate, useParams } from 'react-router'
import { ArrowLeft, HelpCircle, Share2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import { toast } from 'sonner'
import { useClaudeWebSocket, type PendingChatQuestion } from '../api/use-claude-ws'
import { turnStatusLine } from '../lib/turn-status'
import { useChatStore } from '../store/chat-store'
import { useConversationMessages } from '../api/use-conversation-messages'
import { useConversations } from '../api/use-conversations'
import { useSendChatMessage } from '../lib/use-send-chat-message'
import { useConnectionToast } from '@/lib/use-connection-toast'
import { useProject } from '@/features/projects/api/use-project'
import { useCanOnProject } from '@/features/projects/lib/use-can-manage-project'
import { GrantName, PermissionNote } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { ChatBanners } from './ChatBanners'
import { ChatInput } from './ChatInput'
import { ConversationSidebar } from './ConversationSidebar'
import { MessageBubble } from './MessageBubble'
import { QueuedMessages } from './QueuedMessages'
import { ShareDialog } from './ShareDialog'
import { StreamingBubble } from './StreamingBubble'
import { SuggestedQuestions } from './SuggestedQuestions'
import { AskUserQuestionCard } from '@/components/common/AskUserQuestionCard'
import { mergeHistoryWithPendingSends, separateQueued } from '../lib/hydrate-history'
import { useLiveTurnHandoff } from '../lib/live-turn-handoff'
import { useTranscriptScroll } from '../lib/use-transcript-scroll'
import type { ChatMessage } from '../types'

const EMPTY_MESSAGES: ChatMessage[] = []

/** Phone-only way back from an open conversation to the history list. */
function BackToChatsLink({ projectId }: { projectId: string }) {
  const navigate = useNavigate()
  return (
    <button
      type="button"
      onClick={() => navigate(`/projects/${projectId}/chat`)}
      aria-label="Back to chats"
      className="-ml-1.5 flex shrink-0 items-center gap-1 rounded-md px-1.5 py-1 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground md:hidden"
    >
      <ArrowLeft aria-hidden="true" className="h-4 w-4" />
      Chats
    </button>
  )
}

function ShareButton({ disabled, onShare }: { disabled: boolean; onShare: () => void }) {
  return (
    <button
      type="button"
      onClick={onShare}
      disabled={disabled}
      title={disabled ? 'Wait for the AI response to finish before sharing' : undefined}
      className="flex shrink-0 items-center gap-1.5 rounded-md border border-border/70 px-2.5 py-1 text-xs font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50 disabled:hover:bg-transparent disabled:hover:text-muted-foreground"
    >
      <Share2 className="h-3.5 w-3.5" /> Share
    </button>
  )
}

function ConversationHeader({
  projectId,
  title,
  canWrite,
  shareDisabled,
  onShare,
}: {
  projectId: string
  title: string
  canWrite: boolean
  shareDisabled: boolean
  onShare: () => void
}) {
  return (
    <div className="flex items-center justify-between gap-2 border-b border-border/60 px-4 py-2">
      <div className="flex min-w-0 items-center gap-1.5">
        <BackToChatsLink projectId={projectId} />
        <h2 className="truncate text-sm font-medium text-foreground">{title}</h2>
      </div>
      {canWrite && <ShareButton disabled={shareDisabled} onShare={onShare} />}
    </div>
  )
}

function ChatHistoryPane({
  projectId,
  conversationId,
  canWrite,
}: {
  projectId: string
  conversationId: string | undefined
  canWrite: boolean
}) {
  return (
    <div
      data-testid="chat-history-pane"
      className={cn(
        'w-full shrink-0 flex-col md:flex md:w-72',
        conversationId ? 'hidden' : 'flex',
      )}
    >
      <ConversationSidebar
        projectId={projectId}
        activeConversationId={conversationId}
        canWrite={canWrite}
      />
    </div>
  )
}

function ChatThreadPane({
  conversationId,
  children,
}: {
  conversationId: string | undefined
  children: ReactNode
}) {
  return (
    <div
      data-testid="chat-thread-pane"
      className={cn(
        'min-w-0 flex-1 flex-col overflow-hidden md:flex',
        conversationId ? 'flex' : 'hidden',
      )}
    >
      {children}
    </div>
  )
}

export default function ChatPage() {
  const { id: projectId, conversationId } = useParams<{ id: string; conversationId?: string }>()
  const navigate = useNavigate()

  const stored = useChatStore(
    (s) => s.messagesByConversation[conversationId ?? ''] ?? EMPTY_MESSAGES,
  )
  const setMessages = useChatStore((s) => s.setMessages)

  const {
    data: history, hasMoreBefore, totalCount, loadedCount, loadEarlier,
  } = useConversationMessages(conversationId)
  // Messages sent while the answer runs wait below it, not in the conversation above it.
  const historyQueued = history?.queued ?? EMPTY_MESSAGES
  const { messages, queued } = useMemo(() => separateQueued(stored, historyQueued), [stored, historyQueued])
  const historyMessages = history?.messages
  // The in-flight turn's answer-so-far from the poll — the fallback source for
  // the live bubble so a mid-turn reload always shows it (see inFlightBubble).
  const historyInFlightAssistant = history?.inFlightAssistant ?? null
  // Server-authoritative completion signal (contract I3): the latest persisted
  // turn has no terminal row yet. Survives navigation (unlike the ephemeral hook
  // `isStreaming`), so the Share gate + working indicator stay correct after the
  // user navigates away mid-turn and back.
  const historyInFlight = history?.inFlight ?? false
  // A parked AskUserQuestion recovered from the persisted transcript — lets a
  // tab that reloaded mid-question re-show + answer the card (the bridge keeps
  // the turn parked until answered). Used when there's no LIVE pending question.
  const historyPendingQuestion = history?.pendingQuestion ?? null
  const { data: convData } = useConversations(projectId)
  // Reading the chat is `chat:view` (the route guard); writing in it is `chat:edit`,
  // which the owner holds by owning the project (ADR-120). Until the project
  // arrives only the grants can answer, so a "no" is not final yet.
  const { data: project, isLoading: projectLoading } = useProject(projectId)
  const canOnProject = useCanOnProject()
  const projectRef = project ?? (projectId ? { id: projectId, owner_id: null } : undefined)
  const canWrite = canOnProject(projectRef, 'chat', 'edit')
  const writeDecided = canWrite || !projectLoading

  const [shareOpen, setShareOpen] = useState(false)

  const activeConversation = useMemo(
    () => convData?.conversations.find((c) => c.id === conversationId) ?? null,
    [convData, conversationId],
  )

  const scrollAreaRef = useRef<HTMLDivElement>(null)
  const contentRef = useRef<HTMLDivElement>(null)


  const {
    sendMessage,
    isConnected,
    isStreaming,
    streamingConversationId,
    streamingText,
    streamingActivity,
    streamingToolCalls,
    streamCompletedLocally,
    liveTurnPrid,
    finalizeLocalStream,
    turnStarted,
    pendingQuestion,
    answerQuestion,
    error,
    fatalError,
    warnings,
    rateLimit,
    dismissWarning,
    dismissRateLimit,
    cancel,
    retry,
  } = useClaudeWebSocket(projectId, conversationId)

  // The LIVE local stream belongs to one conversation; only reflect its tokens
  // (the streaming bubble) while that conversation is on screen.
  const localStreamingHere = isStreaming && streamingConversationId === conversationId

  // "A turn is in progress for this conversation" — true for the live local
  // stream OR, after navigating back mid-turn (no local stream), when history
  // says the latest turn hasn't terminated. Drives the input gate, the Share
  // gate, and the working indicator so they stay correct across navigation.
  const isStreamingHere = localStreamingHere || historyInFlight

  // Until the handoff, isStreaming stays set so the live final bubble bridges the gap — no flash of
  // the slightly-behind polled partial, no double-render (the answer is never written to the store).
  // Only the conversation on screen hands off; a turn streamed in another tab settles via its own poll.
  useLiveTurnHandoff({
    streamingHere: localStreamingHere,
    completedLocally: streamCompletedLocally,
    historyInFlight,
    liveTurnPrid,
    endedTurns: history?.endedTurns,
  }, finalizeLocalStream)

  // Hydrate the store from the persisted transcript — even WHILE a local stream
  // is active. ``historyMessages`` holds the settled turns + the in-flight turn's
  // USER message (NOT its assistant answer — that is rendered separately by the
  // live bubble / polled partial), so hydrating during a stream can't
  // double-render the answer. This is what makes the user's question visible on
  // a mid-turn reload (a fresh page has no optimistic echo). The transcript
  // always wins; the only thing carried over from the live store is a message
  // the server has not been seen to take yet (mergeHistoryWithPendingSends).
  useEffect(() => {
    if (!conversationId || !historyMessages) return
    const live = useChatStore.getState().messagesByConversation[conversationId]
    setMessages(conversationId, mergeHistoryWithPendingSends(historyMessages, live))
  }, [conversationId, historyMessages, setMessages])

  // A question answered locally this session — suppress its recovered (polled)
  // card until the poll confirms the ``question_answered`` row, so the card
  // doesn't flash back for the ~1s the persist takes.
  const [answeredQuestionId, setAnsweredQuestionId] = useState<string | null>(null)
  const handleAnswerQuestion = useCallback(
    (questionId: string, answer: string) => {
      setAnsweredQuestionId(questionId)
      answerQuestion(questionId, answer)
    },
    [answerQuestion],
  )

  // A mid-turn AskUserQuestion only renders in the conversation it belongs to.
  // Prefer the LIVE pending question; fall back to one recovered from the poll
  // (mid-question reload) — built into the same shape by adding conversationId.
  const recoveredQuestion = useMemo<PendingChatQuestion | null>(() => {
    if (!historyPendingQuestion || !conversationId) return null
    if (historyPendingQuestion.questionId === answeredQuestionId) return null
    return {
      conversationId,
      questionId: historyPendingQuestion.questionId,
      questions: historyPendingQuestion.questions,
    }
  }, [historyPendingQuestion, conversationId, answeredQuestionId])

  const pendingQuestionHere =
    (pendingQuestion && pendingQuestion.conversationId === conversationId
      ? pendingQuestion
      : null) ?? recoveredQuestion

  useConnectionToast(isConnected, { label: 'Claude chat' })

  // Resolve (or create) the conversation, then send — answered with the bridge's
  // word, so the composer clears only on the server's `ok`.
  const handleSend = useSendChatMessage({ projectId, conversationId, sendMessage })
  // A suggestion is not text the person typed, so a refusal has no draft to stay
  // in — it still reaches the screen.
  const sendSuggestion = useCallback(
    (question: string) => {
      void handleSend(question).then((result) => {
        if (!result.ok) toast.error(result.reason)
      })
    },
    [handleSend],
  )

  // Sticking to the newest message, fetching older ones near the top and
  // holding the reader's place when they land — one owner, because the three
  // interact (see use-transcript-scroll.ts).
  const { requestEarlier } = useTranscriptScroll({
    scrollRef: scrollAreaRef,
    contentRef,
    itemCount: messages.length,
    hasMoreBefore,
    loadEarlier,
    streaming: isStreamingHere,
    conversationId,
  })

  const hasToolCalls = streamingToolCalls.length > 0
  const hasActivity = streamingActivity.length > 0
  // The in-flight turn's answer bubble, from exactly ONE source:
  //   * the LIVE local token stream when this socket owns the turn, else
  //   * the polled partial from history (mid-turn reload / navigated back).
  // Either way the answer-so-far is visible and never double-rendered.
  const inFlightBubble = useMemo<ChatMessage | null>(() => {
    if (localStreamingHere) {
      return {
        role: 'assistant',
        content: streamingText,
        toolCalls: hasToolCalls ? streamingToolCalls : undefined,
        activity: hasActivity ? streamingActivity : undefined,
      }
    }
    return historyInFlight ? historyInFlightAssistant : null
  }, [
    localStreamingHere, streamingText, hasToolCalls, streamingToolCalls,
    hasActivity, streamingActivity, historyInFlight, historyInFlightAssistant,
  ])

  // A turn in flight always gets an answer bubble — empty at first, rendering
  // dots. So the bubble's PRESENCE says nothing, and gating the status line on
  // its absence (which is what this did) made the line unreachable for the one
  // person it was written for: whoever just pressed Send. The bubble is the
  // placeholder; the caption under it is what has to be honest.
  const showRemoteWorking = isStreamingHere && !inFlightBubble

  // …but say WHICH of the two "in flight" means. `isStreamingHere` covers both
  // "the runner is working" and "the message was accepted and nothing has
  // begun", and calling the second one WORKING is the lie ADR-069 removed from
  // the workspace and never removed here. Movement is reserved for progress.
  //
  // `turnStarted` is local to THIS socket, so a turn adopted from the poll (a
  // reload, a second tab) has no live frames to prove itself with. There the
  // polled partial answer is the proof and renders as `inFlightBubble` instead
  // of this indicator — so only the LOCAL sender can tell the two apart, and a
  // remote turn must not be slandered as queued.
  const workingHere = localStreamingHere ? turnStarted : true

  // Counts nothing on purpose: what is running is the tool row's job, and it
  // sits fifteen pixels above this line. Two counts of overlapping things in one
  // glance is a puzzle for the reader, not information.
  const statusLine = turnStatusLine({
    streaming: isStreamingHere && !pendingQuestionHere,
    started: workingHere,
    hasOutput: Boolean(inFlightBubble?.content) || Boolean(inFlightBubble?.toolCalls?.length),
  })

  if (!projectId) return null

  return (
    <div className="absolute inset-0 flex overflow-hidden">
      {/* A phone holds one pane at a time; from md up both sit side by side. */}
      <ChatHistoryPane
        projectId={projectId}
        conversationId={conversationId}
        canWrite={canWrite}
      />

      <ChatThreadPane conversationId={conversationId}>
        {conversationId && (
          <ConversationHeader
            projectId={projectId}
            title={activeConversation?.title || 'Untitled chat'}
            canWrite={canWrite}
            shareDisabled={isStreamingHere}
            onShare={() => setShareOpen(true)}
          />
        )}

        <ChatBanners
          fatalError={fatalError}
          isConnected={isConnected}
          error={error}
          rateLimit={rateLimit}
          warnings={warnings}
          onRetry={retry}
          onRunAnalysis={() => navigate(`/projects/${projectId}`)}
          onDismissWarning={dismissWarning}
          onDismissRateLimit={dismissRateLimit}
        />

        <div
          ref={scrollAreaRef}
          className="min-h-0 flex-1 overflow-y-auto overflow-x-hidden"
          style={{ scrollbarGutter: 'stable' }}
        >
          <div ref={contentRef} className="mx-auto max-w-4xl space-y-4 p-4">
            {messages.length === 0 && queued.length === 0 && !inFlightBubble && !pendingQuestionHere
              && !isStreamingHere ? (
              canWrite && <SuggestedQuestions onSelect={sendSuggestion} />
            ) : (
              <>
                {/* Where the loaded window ends. Silence here would read as
                    the start of the conversation — which is exactly how a
                    1000-row window went unnoticed in production. */}
                {messages.length > 0 && (
                  <p className="pb-1 text-center text-xs text-muted-foreground">
                    {hasMoreBefore ? (
                      <button
                        type="button"
                        onClick={requestEarlier}
                        className="underline underline-offset-2 opacity-80 hover:opacity-100"
                      >
                        Load earlier messages
                        {totalCount > 0 && ` · ${loadedCount} of ${totalCount} loaded`}
                      </button>
                    ) : (
                      'Start of the conversation'
                    )}
                  </p>
                )}
                {messages.map((msg, i) => (
                  <MessageBubble
                    key={msg.rowId ?? `local-${i}`}
                    message={msg}
                    conversationId={conversationId}
                  />
                ))}
                {(inFlightBubble || (showRemoteWorking && !pendingQuestionHere)) && (
                  <div className="space-y-1">
                    <StreamingBubble
                      message={inFlightBubble ?? { role: 'assistant', content: '' }}
                    />
                    {statusLine && (
                      <p className="pl-1 text-xs text-muted-foreground">{statusLine}</p>
                    )}
                  </div>
                )}
                {pendingQuestionHere && (
                  <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/5 p-4">
                    <div className="mb-2 flex items-center gap-2 text-xs font-medium uppercase tracking-wider text-emerald-600 dark:text-emerald-400">
                      <HelpCircle className="h-3.5 w-3.5" />
                      <span>The assistant needs your input</span>
                    </div>
                    <AskUserQuestionCard
                      questionId={pendingQuestionHere.questionId}
                      questions={pendingQuestionHere.questions}
                      onAnswer={handleAnswerQuestion}
                    />
                  </div>
                )}
                <QueuedMessages messages={queued} />
              </>
            )}
          </div>
        </div>

        {writeDecided && !canWrite ? (
          // Where the composer would be, one line on why it is not — the same height
          // band, so the transcript does not jump when the answer arrives.
          <div className="border-t p-4">
            <PermissionNote testId="chat-read-only" className="mx-auto max-w-3xl">
              You can read this project&apos;s chats. Writing in them needs{' '}
              <GrantName>{grantLabel('project_feature', 'chat', 'edit')}</GrantName>.
            </PermissionNote>
          </div>
        ) : (
          <ChatInput
            onSend={handleSend}
            onClear={() => navigate(`/projects/${projectId}/chat`)}
            onCancel={cancel}
            conversationId={conversationId}
            disabled={Boolean(fatalError) || !writeDecided}
            isStreaming={isStreamingHere}
            hasMessages={messages.length > 0}
          />
        )}
      </ChatThreadPane>

      <ShareDialog
        conversationId={conversationId ?? null}
        conversationTitle={activeConversation?.title ?? ''}
        open={shareOpen}
        onOpenChange={setShareOpen}
        isStreaming={isStreamingHere}
      />
    </div>
  )
}
