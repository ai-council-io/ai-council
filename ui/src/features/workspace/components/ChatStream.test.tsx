import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import type { TaskTokenSummary } from '@/types/api'
import type { ChatEvent, ModelTokens } from '../types/chat-events'
import { ChatStream } from './ChatStream'


describe('ChatStream — empty state', () => {
  it('renders em-dash empty copy when no events', () => {
    render(<ChatStream events={[]} />)
    expect(screen.getByText(/no messages yet/i)).toBeInTheDocument()
  })

  it('does not render the empty slab when events are present', () => {
    render(
      <ChatStream
        events={[{ type: 'text_delta', id: 't1', text: 'hello' }]}
      />,
    )
    expect(screen.queryByText(/no messages yet/i)).not.toBeInTheDocument()
  })
})


describe('ChatStream — header strip', () => {
  it('names the stream in plain words', () => {
    render(<ChatStream events={[]} />)
    expect(screen.getByText(/^conversation$/i)).toBeInTheDocument()
  })

  it('shows pulse dot when isStreaming=true', () => {
    render(<ChatStream events={[]} isStreaming />)
    expect(screen.getByTestId('chat-stream-pulse')).toBeInTheDocument()
  })

  it('hides pulse dot when isStreaming=false', () => {
    render(<ChatStream events={[]} isStreaming={false} />)
    expect(screen.queryByTestId('chat-stream-pulse')).not.toBeInTheDocument()
  })
})


describe('ChatStream — agent-working indicator', () => {
  const userMsg: ChatEvent = {
    type: 'user_message',
    id: 'optimistic:1',
    content: 'do the thing',
    attachments: [],
  }

  it('shows the working indicator while streaming', () => {
    render(<ChatStream events={[userMsg]} isStreaming />)
    expect(screen.getByTestId('chat-working-indicator')).toBeInTheDocument()
  })

  it('reads "thinking" before any assistant output this turn', () => {
    render(<ChatStream events={[userMsg]} isStreaming />)
    const row = screen.getByTestId('chat-working-indicator')
    expect(within(row).getByText(/thinking/i)).toBeInTheDocument()
  })

  it('reads "working" once assistant text has started', () => {
    render(
      <ChatStream
        events={[userMsg, { type: 'text_delta', id: 'optimistic:1:text', text: 'on it' }]}
        isStreaming
      />,
    )
    const row = screen.getByTestId('chat-working-indicator')
    expect(within(row).getByText(/working/i)).toBeInTheDocument()
  })

  it('hides the indicator when not streaming', () => {
    render(<ChatStream events={[userMsg]} isStreaming={false} />)
    expect(
      screen.queryByTestId('chat-working-indicator'),
    ).not.toBeInTheDocument()
  })

  it('shows the indicator for turnPhase=running', () => {
    render(<ChatStream events={[userMsg]} isStreaming turnPhase="running" />)
    expect(screen.getByTestId('chat-working-indicator')).toBeInTheDocument()
  })

  it('HIDES the indicator on a parked question (turnPhase=awaiting)', () => {
    // isStreaming is true (a turn is open) but the worker is waiting on the
    // user — no spurious "working" spinner. This is the fix for the spinner
    // that kept pulsing on a parked question.
    const question: ChatEvent = {
      type: 'question_raised', id: 'q1', question: 'which file?',
    }
    render(
      <ChatStream events={[userMsg, question]} isStreaming turnPhase="awaiting" />,
    )
    expect(
      screen.queryByTestId('chat-working-indicator'),
    ).not.toBeInTheDocument()
  })

  it('renders a "queued" badge on a type-ahead queued user message', () => {
    const queuedMsg: ChatEvent = {
      type: 'user_message',
      id: 'p2',
      content: 'do this next',
      attachments: [],
      queued: true,
    }
    render(<ChatStream events={[userMsg, queuedMsg]} isStreaming />)
    const badge = screen.getByTestId('user-message-queued-badge')
    expect(badge).toHaveTextContent(/queued/i)
    // The non-queued message has no badge → exactly one badge for the queued one.
    expect(screen.getAllByTestId('user-message-queued-badge')).toHaveLength(1)
  })

  it('shows NO queued badge on a normal (running) user message', () => {
    render(<ChatStream events={[userMsg]} isStreaming />)
    expect(
      screen.queryByTestId('user-message-queued-badge'),
    ).not.toBeInTheDocument()
  })

  it('suppresses the indicator while an in-flight tool-call is the latest item', () => {
    render(
      <ChatStream
        events={[
          userMsg,
          { type: 'tool_start', id: 'tc1', tool: 'Read', input: { file_path: '/a.py' } },
        ]}
        isStreaming
      />,
    )
    // The ToolPill carries its own "running" pulse, so no second indicator.
    expect(
      screen.queryByTestId('chat-working-indicator'),
    ).not.toBeInTheDocument()
  })

  it('shows the indicator again once the in-flight tool completes', () => {
    render(
      <ChatStream
        events={[
          userMsg,
          { type: 'tool_start', id: 'tc1', tool: 'Read', input: { file_path: '/a.py' } },
          { type: 'tool_result', id: 'tc1', content: 'ok', isError: false, councilNotice: false },
        ]}
        isStreaming
      />,
    )
    expect(screen.getByTestId('chat-working-indicator')).toBeInTheDocument()
  })
})


describe('ChatStream — per-event rendering', () => {
  it('text_delta surfaces the text body', () => {
    render(
      <ChatStream
        events={[{ type: 'text_delta', id: 't1', text: 'Hello world' }]}
      />,
    )
    expect(screen.getByText('Hello world')).toBeInTheDocument()
  })

  it('tool_start without result renders in-flight ToolCallRow (T6.4)', () => {
    render(
      <ChatStream
        events={[
          {
            type: 'tool_start',
            id: 'x',
            tool: 'Read',
            input: { file_path: '/a/UserService.py' },
          },
        ]}
      />,
    )
    // Paired into a tool-call render item; in-flight verb + path surface.
    expect(screen.getByTestId('tool-call-x')).toBeInTheDocument()
    expect(screen.getByText('Reading')).toBeInTheDocument()
    expect(screen.getByText(/UserService\.py/)).toBeInTheDocument()
  })

  it('tool_start + tool_result pair into completed ToolCallRow (T6.4)', () => {
    render(
      <ChatStream
        events={[
          { type: 'tool_start', id: 'x', tool: 'Read', input: {} },
          { type: 'tool_result', id: 'x', content: 'line1\nline2\nline3', isError: false, councilNotice: false },
        ]}
      />,
    )
    expect(screen.getByTestId('tool-call-x')).toBeInTheDocument()
    // Read is non-edit-class → collapsed slab with line count.
    expect(screen.getByText(/3 lines/i)).toBeInTheDocument()
    expect(screen.queryByText('line1')).not.toBeInTheDocument()
  })

  it('Edit tool_start + tool_result renders diff summary card (T6.4)', () => {
    render(
      <ChatStream
        events={[
          {
            type: 'tool_start',
            id: 'e1',
            tool: 'Edit',
            input: { file_path: '/x.py' },
          },
          {
            type: 'tool_result',
            id: 'e1',
            content: '1 file changed, +5/-2',
            isError: false,
            councilNotice: false,
          },
        ]}
      />,
    )
    expect(screen.getByTestId('diff-summary-e1')).toBeInTheDocument()
    expect(screen.getByText('+5')).toBeInTheDocument()
    expect(screen.getByText('−2')).toBeInTheDocument()
  })

  it('forwards onJumpToDiff to ToolCallRow diff card (T6.4)', () => {
    const onJump = vi.fn()
    render(
      <ChatStream
        onJumpToDiff={onJump}
        events={[
          {
            type: 'tool_start',
            id: 'e1',
            tool: 'Write',
            input: { file_path: '/new.py' },
          },
          {
            type: 'tool_result',
            id: 'e1',
            content: '+1/-0',
            isError: false,
            councilNotice: false,
          },
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('diff-summary-e1'))
    expect(onJump).toHaveBeenCalledWith('e1')
  })

  it('non-destructive permission_request renders inline Approve/Deny + Review hidden', () => {
    render(
      <ChatStream
        events={[
          { type: 'permission_request', id: 'p1', prompt: 'Read /etc/hosts?', destructive: false },
        ]}
      />,
    )
    expect(screen.getByText(/Read \/etc\/hosts\?/)).toBeInTheDocument()
    expect(screen.getByTestId('permission-approve-p1')).toBeInTheDocument()
    expect(screen.getByTestId('permission-deny-p1')).toBeInTheDocument()
    expect(screen.queryByTestId('permission-review-p1')).not.toBeInTheDocument()
  })

  it('destructive permission_request renders single Review button (no inline approve)', () => {
    render(
      <ChatStream
        events={[
          { type: 'permission_request', id: 'p2', prompt: 'rm -rf /tmp/scratch', destructive: true },
        ]}
      />,
    )
    expect(screen.getByTestId('permission-review-p2')).toBeInTheDocument()
    expect(screen.queryByTestId('permission-approve-p2')).not.toBeInTheDocument()
  })

  it('question_raised renders the question in a distinct callout', () => {
    render(
      <ChatStream
        events={[
          { type: 'question_raised', id: 'q1', question: 'Which branch base?' },
        ]}
      />,
    )
    expect(screen.getByText('Which branch base?')).toBeInTheDocument()
    const block = screen.getByTestId('event-q1')
    expect(block.getAttribute('data-event-type')).toBe('question_raised')
  })

  it('question_raised exposes textarea + Send button (T6.8)', () => {
    render(
      <ChatStream
        events={[{ type: 'question_raised', id: 'q1', question: 'Which branch base?' }]}
      />,
    )
    expect(screen.getByTestId('question-input-q1')).toBeInTheDocument()
    expect(screen.getByTestId('question-send-q1')).toBeInTheDocument()
  })

  const model = (name: string, counts: Partial<ModelTokens>): ModelTokens => ({
    model: name, input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_creation_tokens: 0,
    cache_creation_five_minute_tokens: 0, cache_creation_one_hour_tokens: 0, thinking_tokens: 0, ...counts,
  })

  const measuredTurn: ChatEvent = {
    type: 'turn_complete',
    duration_ms: 2100,
    tokens: {
      reported: true,
      models: [
        model('claude-sonnet-5-5', { input_tokens: 12, output_tokens: 3_400, cache_read_tokens: 98_800 }),
        model('claude-haiku-4-5', { output_tokens: 600, cache_creation_tokens: 4_300 }),
      ],
    },
  }

  it('turn_complete footer reads each kind summed over every model, and no price', () => {
    render(<ChatStream events={[measuredTurn]} />)
    const row = within(screen.getByTestId('event-turn-complete'))
    expect(row.getByTestId('turn-tokens-input_tokens')).toHaveTextContent('input 12')
    expect(row.getByTestId('turn-tokens-output_tokens')).toHaveTextContent('output 4k')
    expect(row.getByTestId('turn-tokens-cache_read_tokens')).toHaveTextContent('cache read 98.8k')
    expect(row.getByTestId('turn-tokens-cache_creation_tokens')).toHaveTextContent('cache write 4.3k')
    expect(row.getByText(/2\.1 s/)).toBeInTheDocument()
    expect(screen.queryByText(/\$/)).not.toBeInTheDocument()
  })

  it('a turn whose tokens were not reported says so, never zero', () => {
    render(<ChatStream events={[{ type: 'turn_complete', duration_ms: 900, tokens: { reported: false, models: [] } }]} />)
    const row = within(screen.getByTestId('event-turn-complete'))
    expect(row.getByText('tokens not reported')).toBeInTheDocument()
    expect(row.queryByTestId('turn-tokens-output_tokens')).not.toBeInTheDocument()
  })

  it('clicking the footer opens the turn tokens by model', () => {
    render(<ChatStream events={[measuredTurn]} />)
    expect(screen.queryByTestId('token-breakdown-modal')).not.toBeInTheDocument()
    fireEvent.click(screen.getByTestId('turn-complete-tokens-trigger'))
    expect(screen.getByTestId('token-breakdown-modal')).toBeInTheDocument()
  })

  it('a row written before tokens existed stays a plain divider', () => {
    render(<ChatStream events={[{ type: 'turn_complete', duration_ms: 1500 }]} />)
    expect(screen.queryByTestId('turn-complete-tokens-trigger')).not.toBeInTheDocument()
    expect(screen.getByText(/1\.5 s/)).toBeInTheDocument()
  })

  const summary = (over: Partial<TaskTokenSummary> = {}): TaskTokenSummary => ({
    input_tokens: 3_000, output_tokens: 12_000, cache_read_tokens: 1_200_000, cache_creation_tokens: 40_000,
    turns_with_tokens: 4, turns_without_tokens: 0, token_caps: {}, ...over,
  })

  it('the header reads the whole task from the gateway summary, not the loaded window', () => {
    render(<ChatStream events={[]} tokenSummary={summary()} />)
    const badge = screen.getByTestId('task-tokens-badge')
    expect(badge).toHaveTextContent('output 12k')
    expect(badge).toHaveTextContent('cache read 1.2M')
    expect(screen.queryByTestId('token-limit-meter')).not.toBeInTheDocument()
  })

  it('a task none of whose turns was measured says so instead of showing zeros', () => {
    render(<ChatStream events={[]} tokenSummary={summary({ turns_with_tokens: 0, turns_without_tokens: 2,
      input_tokens: 0, output_tokens: 0, cache_read_tokens: 0, cache_creation_tokens: 0 })} />)
    const badge = screen.getByTestId('task-tokens-badge')
    expect(badge).toHaveTextContent('Task tokens not reported')
    expect(badge).not.toHaveTextContent(/\b0\b/)
  })

  it('turns nobody measured are named beside the totals', () => {
    render(<ChatStream events={[]} tokenSummary={summary({ turns_without_tokens: 2 })} />)
    expect(screen.getByTestId('task-tokens-badge')).toHaveTextContent('+ unmeasured')
    expect(screen.getByTestId('task-tokens-badge').getAttribute('title')).toMatch(/2 turns reported no tokens/)
  })

  it('a limit replaces the badge with a reading per limited kind', () => {
    render(<ChatStream events={[]} tokenSummary={summary({ token_caps: { output_tokens: 100_000 } })} />)
    const meter = screen.getByTestId('token-limit-meter')
    expect(meter).toHaveAttribute('data-budget-level', 'ok')
    expect(screen.getByTestId('token-limit-output_tokens')).toHaveTextContent('Output 12k / 100k')
    expect(screen.queryByTestId('token-limit-input_tokens')).not.toBeInTheDocument()
    expect(screen.queryByTestId('task-tokens-badge')).not.toBeInTheDocument()
  })

  it('a reached limit shows the banner naming the kind', () => {
    render(<ChatStream events={[]} tokenSummary={summary({ token_caps: { output_tokens: 10_000, input_tokens: 10_000 } })} />)
    expect(screen.getByTestId('token-limit-meter')).toHaveAttribute('data-budget-level', 'exceeded')
    const banner = screen.getByTestId('token-limit-banner')
    expect(banner).toHaveTextContent('Output 12k of 10k')
    expect(banner).not.toHaveTextContent('Input')
  })

  it('no readout before the summary arrives', () => {
    render(<ChatStream events={[measuredTurn]} />)
    expect(screen.queryByTestId('task-tokens-badge')).not.toBeInTheDocument()
    expect(screen.queryByTestId('token-limit-meter')).not.toBeInTheDocument()
  })

  it('error renders destructive-tinted slab with code + message', () => {
    render(
      <ChatStream
        events={[
          { type: 'error', message: 'Bridge died', code: 'transport_lost' },
        ]}
      />,
    )
    expect(screen.getByText('Bridge died')).toBeInTheDocument()
    expect(screen.getByText(/transport_lost/)).toBeInTheDocument()
  })

  it('thinking_delta renders inside an accordion (T6.3)', () => {
    render(
      <ChatStream
        events={[{ type: 'thinking_delta', id: 'th1', text: 'pondering the approach' }]}
      />,
    )
    // Accordion header is always present even when collapsed.
    expect(screen.getByTestId('thinking-accordion')).toBeInTheDocument()
    // Default collapsed → text body NOT rendered.
    expect(screen.queryByText(/pondering the approach/)).not.toBeInTheDocument()
  })

  it('thinking accordion auto-opens during streaming when latest', () => {
    render(
      <ChatStream
        isStreaming
        events={[{ type: 'thinking_delta', id: 'th1', text: 'live thought' }]}
      />,
    )
    expect(screen.getByText(/live thought/)).toBeInTheDocument()
  })

  it('mentor review_ok renders the backend content (turn-boundary watch marker)', () => {
    // The WATCH defaults to ON-TRACK and is otherwise silent; the turn-end
    // `review_ok` marker makes the supervision observably closed. The row is
    // content-driven so the backend can phrase the close precisely.
    render(
      <ChatStream
        events={[
          {
            type: 'mentor_message',
            id: 'm1',
            variant: 'review_ok',
            content: 'Mentor watched this turn — no concerns.',
          },
        ]}
      />,
    )
    expect(
      screen.getByText('Mentor watched this turn — no concerns.'),
    ).toBeInTheDocument()
  })

  it('mentor review_ok falls back to a default when content is empty', () => {
    render(
      <ChatStream
        events={[{ type: 'mentor_message', id: 'm1', variant: 'review_ok', content: '' }]}
      />,
    )
    expect(screen.getByText(/no changes needed/i)).toBeInTheDocument()
  })
})


describe('ChatStream — permission flow (T6.8)', () => {
  it('Approve fires onAnswerPermission(id, "allow")', () => {
    const onAnswer = vi.fn()
    render(
      <ChatStream
        onAnswerPermission={onAnswer}
        events={[
          { type: 'permission_request', id: 'p1', prompt: 'Read /etc/hosts?', destructive: false },
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('permission-approve-p1'))
    expect(onAnswer).toHaveBeenCalledWith('p1', 'allow')
  })

  it('Deny fires onAnswerPermission(id, "deny") (single click)', () => {
    const onAnswer = vi.fn()
    render(
      <ChatStream
        onAnswerPermission={onAnswer}
        events={[
          { type: 'permission_request', id: 'p1', prompt: 'Read /etc/hosts?', destructive: false },
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('permission-deny-p1'))
    expect(onAnswer).toHaveBeenCalledWith('p1', 'deny')
  })

  it('resolved allow renders approved badge instead of buttons', () => {
    render(
      <ChatStream
        permissionResolutions={{ p1: 'allow' }}
        events={[
          { type: 'permission_request', id: 'p1', prompt: 'Read /etc/hosts?', destructive: false },
        ]}
      />,
    )
    expect(screen.getByText(/approved/i)).toBeInTheDocument()
    expect(screen.queryByTestId('permission-approve-p1')).not.toBeInTheDocument()
    expect(screen.queryByTestId('permission-deny-p1')).not.toBeInTheDocument()
  })

  it('resolved deny renders denied badge', () => {
    render(
      <ChatStream
        permissionResolutions={{ p1: 'deny' }}
        events={[
          { type: 'permission_request', id: 'p1', prompt: 'x', destructive: false },
        ]}
      />,
    )
    expect(screen.getByText(/denied/i)).toBeInTheDocument()
  })

  it('destructive Review opens modal with full prompt', () => {
    render(
      <ChatStream
        events={[
          {
            type: 'permission_request',
            id: 'p2',
            prompt: 'rm -rf /tmp/scratch',
            destructive: true,
          },
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('permission-review-p2'))
    expect(screen.getByTestId('permission-modal-p2')).toBeInTheDocument()
    // Modal carries the full prompt in monospace.
    const modal = screen.getByTestId('permission-modal-p2')
    expect(modal.textContent).toContain('rm -rf /tmp/scratch')
  })

  it('destructive Approve requires 2 clicks (first reveals confirm strip)', () => {
    const onAnswer = vi.fn()
    render(
      <ChatStream
        onAnswerPermission={onAnswer}
        events={[
          {
            type: 'permission_request',
            id: 'p2',
            prompt: 'rm -rf /tmp/scratch',
            destructive: true,
          },
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('permission-review-p2'))
    fireEvent.click(screen.getByTestId('permission-modal-approve-p2'))
    // First click reveals confirm strip, doesn't fire callback yet.
    expect(onAnswer).not.toHaveBeenCalled()
    expect(screen.getByTestId('permission-modal-confirm-p2')).toBeInTheDocument()
    // Second click on the explicit confirm button fires.
    fireEvent.click(screen.getByTestId('permission-modal-confirm-p2'))
    expect(onAnswer).toHaveBeenCalledWith('p2', 'allow')
  })

  it('destructive Deny in modal is single-click (no confirm)', () => {
    const onAnswer = vi.fn()
    render(
      <ChatStream
        onAnswerPermission={onAnswer}
        events={[
          {
            type: 'permission_request',
            id: 'p2',
            prompt: 'rm -rf /tmp/scratch',
            destructive: true,
          },
        ]}
      />,
    )
    fireEvent.click(screen.getByTestId('permission-review-p2'))
    fireEvent.click(screen.getByTestId('permission-modal-deny-p2'))
    expect(onAnswer).toHaveBeenCalledWith('p2', 'deny')
  })
})


describe('ChatStream — question flow (T6.8)', () => {
  it('Send fires onAnswerQuestion(id, answer)', () => {
    const onAnswer = vi.fn()
    render(
      <ChatStream
        onAnswerQuestion={onAnswer}
        events={[{ type: 'question_raised', id: 'q1', question: 'Which branch?' }]}
      />,
    )
    fireEvent.change(screen.getByTestId('question-input-q1'), {
      target: { value: 'main' },
    })
    fireEvent.click(screen.getByTestId('question-send-q1'))
    expect(onAnswer).toHaveBeenCalledWith('q1', 'main')
  })

  it('Send accepts empty answer (means "no additional context")', () => {
    const onAnswer = vi.fn()
    render(
      <ChatStream
        onAnswerQuestion={onAnswer}
        events={[{ type: 'question_raised', id: 'q1', question: 'x?' }]}
      />,
    )
    fireEvent.click(screen.getByTestId('question-send-q1'))
    expect(onAnswer).toHaveBeenCalledWith('q1', '')
  })

  it('resolved question hides input + shows the answer in italic', () => {
    render(
      <ChatStream
        questionResolutions={{ q1: { answer: 'main', status: 'submitted' } }}
        events={[{ type: 'question_raised', id: 'q1', question: 'x?' }]}
      />,
    )
    expect(screen.queryByTestId('question-input-q1')).not.toBeInTheDocument()
    expect(screen.getByText('main')).toBeInTheDocument()
  })
})


describe('ChatStream — order + forward-compat', () => {
  it('renders events in input order', () => {
    // Heterogeneous mix so groupChatEvents keeps each item separate —
    // consecutive text_deltas now fold into a single text-group, which
    // would defeat the ordering check.
    const events: ChatEvent[] = [
      { type: 'text_delta', id: 'a', text: 'First' },
      { type: 'tool_start', id: 'b', tool: 'Read', input: {} },
      { type: 'tool_result', id: 'b', content: 'ok', isError: false, councilNotice: false },
      { type: 'text_delta', id: 'c', text: 'Third' },
    ]
    const { container } = render(<ChatStream events={events} />)
    const rendered = Array.from(
      container.querySelectorAll('[data-event-id]'),
    ).map((el) => el.getAttribute('data-event-id'))
    expect(rendered).toEqual(['a', 'b', 'c'])
  })

  it('joins consecutive text_delta into a single block (no mid-paragraph splits)', () => {
    // Regression: claude-code stream-json sometimes splits prose on
    // arbitrary token boundaries (e.g. "claude-haiku-4" / "-5-20251001").
    // Each delta used to render as its own block, producing visible
    // line breaks mid-word. The text-group renderer concatenates them.
    const events: ChatEvent[] = [
      { type: 'text_delta', id: 'a', text: 'claude-haiku-4' },
      { type: 'text_delta', id: 'a', text: '-5-20251001' },
    ]
    const { container } = render(<ChatStream events={events} />)
    const blocks = container.querySelectorAll('[data-event-type="text_delta"]')
    expect(blocks).toHaveLength(1)
    expect(blocks[0]?.textContent).toBe('claude-haiku-4-5-20251001')
  })

  it('silently skips unknown event types (forward compat for T6.7+)', () => {
    // Simulate a future bridge event this UI version doesn't know about.
    // Cast the heterogeneous array through unknown to bypass the exhaustive
    // `ChatEvent` union — the whole POINT of this test is that runtime-
    // garbage events don't crash the renderer.
    // Use a non-text event between the two text_delta so they stay
    // separate after the unknown filter (otherwise they'd fold).
    const events = [
      { type: 'text_delta', id: 'a', text: 'ok' },
      { type: 'future_event', id: 'z', anything: 42 },
      { type: 'tool_start', id: 'tk', tool: 'Read', input: {} },
      { type: 'text_delta', id: 'b', text: 'also ok' },
    ] as unknown as ChatEvent[]
    const { container } = render(<ChatStream events={events} />)
    const rendered = Array.from(
      container.querySelectorAll('[data-event-type]'),
    ).map((el) => el.getAttribute('data-event-type'))
    // Unknown event dropped, known events preserved in order.
    // ToolCallRow sets data-event-type="tool-call" (not "tool_start").
    expect(rendered).toEqual(['text_delta', 'tool-call', 'text_delta'])
  })
})


describe('ChatStream — Mode 5 structured question_raised', () => {
  function questionEvent(payload: unknown): ChatEvent {
    return {
      type: 'question_raised',
      id: 'q1',
      question: JSON.stringify(payload),
    } as ChatEvent
  }

  it('renders structured options and submits the chosen label as answers JSON', () => {
    const onAnswerQuestion = vi.fn()
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'question',
            questions: [
              {
                question: 'Pick a color',
                header: 'Color',
                multiSelect: false,
                options: [
                  { label: 'Red', description: 'the red one' },
                  { label: 'Blue' },
                ],
              },
            ],
          }),
        ]}
        onAnswerQuestion={onAnswerQuestion}
      />,
    )
    // Options rendered.
    expect(screen.getByTestId('opt-0-Red')).toBeInTheDocument()
    expect(screen.getByTestId('opt-0-Blue')).toBeInTheDocument()
    // Submit is disabled until a choice is made.
    expect(screen.getByTestId('question-submit-q1')).toBeDisabled()
    fireEvent.click(screen.getByTestId('opt-0-Blue'))
    fireEvent.click(screen.getByTestId('question-submit-q1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ answers: { 'Pick a color': 'Blue' } }),
    )
  })

  it('says when an answered card had to be sent as a new turn', () => {
    // The turn that asked the question was already gone, so the answer became
    // a fresh message. Without this line the transcript shows a resolved card
    // followed by a new turn nobody can account for — which is how the person
    // on task 836b87d2 was left unable to tell a working answer from a lost one.
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'question',
            questions: [{
              question: 'Pick a color',
              header: 'Color',
              multiSelect: false,
              options: [{ label: 'Red' }, { label: 'Blue' }],
            }],
          }),
        ]}
        questionResolutions={{ q1: { answer: 'Blue', status: 'resumed' } }}
      />,
    )
    expect(screen.getByText(/sent as a new\s+message/)).toBeInTheDocument()
  })

  it('does not claim a resumed turn for an ordinary answered card', () => {
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'question',
            questions: [{
              question: 'Pick a color',
              header: 'Color',
              multiSelect: false,
              options: [{ label: 'Red' }, { label: 'Blue' }],
            }],
          }),
        ]}
        questionResolutions={{ q1: { answer: 'Blue', status: 'submitted' } }}
      />,
    )
    expect(screen.queryByText(/sent as a new/)).not.toBeInTheDocument()
  })

  it('supports the Other free-text escape hatch', () => {
    const onAnswerQuestion = vi.fn()
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'question',
            questions: [
              { question: 'Which db?', multiSelect: false, options: [{ label: 'Postgres' }] },
            ],
          }),
        ]}
        onAnswerQuestion={onAnswerQuestion}
      />,
    )
    fireEvent.click(screen.getByTestId('opt-0-other'))
    fireEvent.change(screen.getByTestId('other-input-0'), { target: { value: 'SQLite' } })
    fireEvent.click(screen.getByTestId('question-submit-q1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ answers: { 'Which db?': 'SQLite' } }),
    )
  })

  it('renders a plan card and approves with decision JSON', () => {
    const onAnswerQuestion = vi.fn()
    render(
      <ChatStream
        events={[
          questionEvent({ kind: 'plan', plan: '# Plan\nDo X', mentor_note: 'Mentor review: ok' }),
        ]}
        onAnswerQuestion={onAnswerQuestion}
      />,
    )
    expect(screen.getByText(/plan approval/i)).toBeInTheDocument()
    expect(screen.getByText(/Mentor review: ok/)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('plan-approve-q1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ decision: 'approve', feedback: '' }),
    )
  })

  it('plan reject reveals a feedback box and sends reject JSON', () => {
    const onAnswerQuestion = vi.fn()
    render(
      <ChatStream
        events={[questionEvent({ kind: 'plan', plan: 'Do X' })]}
        onAnswerQuestion={onAnswerQuestion}
      />,
    )
    // First click reveals the feedback textarea (does not submit yet).
    fireEvent.click(screen.getByTestId('plan-reject-q1'))
    expect(onAnswerQuestion).not.toHaveBeenCalled()
    fireEvent.change(screen.getByTestId('plan-feedback-q1'), {
      target: { value: 'add tests first' },
    })
    fireEvent.click(screen.getByTestId('plan-reject-q1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ decision: 'reject', feedback: 'add tests first' }),
    )
  })

  it('falls back to a free-text box for plain (non-JSON) questions', () => {
    const onAnswerQuestion = vi.fn()
    render(
      <ChatStream
        events={[{ type: 'question_raised', id: 'q1', question: 'just text?' } as ChatEvent]}
        onAnswerQuestion={onAnswerQuestion}
      />,
    )
    expect(screen.getByTestId('question-input-q1')).toBeInTheDocument()
    fireEvent.change(screen.getByTestId('question-input-q1'), { target: { value: 'yes' } })
    fireEvent.click(screen.getByTestId('question-send-q1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith('q1', 'yes')
  })

  it('renders a display-only auto-approved notice (no buttons)', () => {
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'plan_auto_approved', plan: 'Do X', reason: 'aligned with conventions',
          }),
        ]}
        onAnswerQuestion={vi.fn()}
      />,
    )
    expect(screen.getByText(/auto-approved by mentor/i)).toBeInTheDocument()
    expect(screen.getByText(/aligned with conventions/)).toBeInTheDocument()
    expect(screen.queryByTestId('plan-approve-q1')).not.toBeInTheDocument()
  })

  it('renders a display-only auto-rejected notice with the correction', () => {
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'plan_auto_rejected', plan: 'Do X', reason: 'add a failing test first',
          }),
        ]}
        onAnswerQuestion={vi.fn()}
      />,
    )
    expect(screen.getByText(/returned the plan for revision/i)).toBeInTheDocument()
    expect(screen.getByText(/add a failing test first/)).toBeInTheDocument()
    expect(screen.queryByTestId('plan-reject-q1')).not.toBeInTheDocument()
  })

  it('deadlocked plan card offers "Chat about this" + "approve anyway"', () => {
    const onAnswerQuestion = vi.fn()
    render(
      <ChatStream
        events={[
          questionEvent({
            kind: 'plan', plan: 'Do X', mentor_note: 'still missing the agent-team roles',
            deadlock: true,
          }),
        ]}
        onAnswerQuestion={onAnswerQuestion}
      />,
    )
    expect(screen.getByText(/couldn.t converge after 3 revisions/i)).toBeInTheDocument()
    expect(screen.getByText(/chat about this/i)).toBeInTheDocument()
    expect(screen.getByText(/approve anyway/i)).toBeInTheDocument()
    // "Chat about this" reveals the discussion box, then sends it as reject feedback.
    fireEvent.click(screen.getByTestId('plan-reject-q1'))
    fireEvent.change(screen.getByTestId('plan-feedback-q1'), {
      target: { value: 'agent-team is overkill here — just ship it' },
    })
    fireEvent.click(screen.getByTestId('plan-reject-q1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith(
      'q1',
      JSON.stringify({ decision: 'reject', feedback: 'agent-team is overkill here — just ship it' }),
    )
  })
})


describe('ChatStream — reauth card (kind:reauth)', () => {
  const AUTH_URL = 'https://claude.com/cai/oauth/authorize?code=true&state=x'

  function reauthEvent(): ChatEvent {
    return {
      type: 'question_raised',
      id: 'r1',
      question: JSON.stringify({
        kind: 'reauth',
        authorize_url: AUTH_URL,
        reason: 'Claude sign-in expired. Sign in to continue.',
      }),
    } as ChatEvent
  }

  it('renders the sign-in link (new tab) and reason', () => {
    render(<ChatStream events={[reauthEvent()]} onAnswerQuestion={vi.fn()} />)
    const link = screen.getByTestId('reauth-signin-r1')
    expect(link).toHaveAttribute('href', AUTH_URL)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'))
    expect(screen.getByText(/sign-in expired/i)).toBeInTheDocument()
  })

  it('submits the pasted code as {code} JSON; disabled until non-empty', () => {
    const onAnswerQuestion = vi.fn()
    render(<ChatStream events={[reauthEvent()]} onAnswerQuestion={onAnswerQuestion} />)
    expect(screen.getByTestId('reauth-submit-r1')).toBeDisabled()
    fireEvent.change(screen.getByTestId('reauth-code-r1'), {
      target: { value: '  the-code  ' },
    })
    fireEvent.click(screen.getByTestId('reauth-submit-r1'))
    expect(onAnswerQuestion).toHaveBeenCalledWith('r1', JSON.stringify({ code: 'the-code' }))
  })

  it('says "signed in" only when the runner accepted the code', () => {
    render(
      <ChatStream
        events={[reauthEvent()]}
        questionResolutions={{ r1: {
          answer: JSON.stringify({ code: 'secret-code' }),
          status: 'accepted',
        } }}
        onAnswerQuestion={vi.fn()}
      />,
    )
    expect(screen.getByText(/signed in/i)).toBeInTheDocument()
    expect(screen.queryByTestId('reauth-code-r1')).not.toBeInTheDocument()
    expect(screen.queryByText(/secret-code/)).not.toBeInTheDocument()
  })

  it('waits rather than claiming success while the code is being checked', () => {
    // The old card collapsed to a green tick the moment the POST landed, which
    // reports delivery, not success (2026-08-18, task 0b5ef2ec).
    render(
      <ChatStream
        events={[reauthEvent()]}
        questionResolutions={{ r1: { answer: 'x', status: 'submitted' } }}
        onAnswerQuestion={vi.fn()}
      />,
    )
    expect(screen.getByTestId('reauth-checking-r1')).toBeInTheDocument()
    expect(screen.queryByText(/signed in/i)).not.toBeInTheDocument()
  })

  it('shows the reason and stops taking input once the runner refused it', () => {
    // The refused card's question id no longer exists on the agent, so an
    // input here would be a control that does nothing — the same lie as the
    // green tick, wearing a different hat. The retry lives on the fresh card.
    render(
      <ChatStream
        events={[reauthEvent()]}
        questionResolutions={{ r1: {
          answer: 'x', status: 'rejected',
          message: 'That is the sign-in link, not the code.',
        } }}
        onAnswerQuestion={vi.fn()}
      />,
    )
    expect(screen.getByTestId('reauth-failure-r1')).toHaveTextContent(
      'That is the sign-in link, not the code.',
    )
    expect(screen.queryByTestId('reauth-code-r1')).not.toBeInTheDocument()
    expect(screen.queryByTestId('reauth-signin-r1')).not.toBeInTheDocument()
    expect(screen.queryByText(/signed in/i)).not.toBeInTheDocument()
  })

  it('says an expired window expired, without offering a dead input', () => {
    render(
      <ChatStream
        events={[reauthEvent()]}
        questionResolutions={{ r1: {
          answer: '', status: 'expired', message: 'Sign-in timed out.',
        } }}
        onAnswerQuestion={vi.fn()}
      />,
    )
    expect(screen.getByTestId('reauth-failure-r1')).toHaveTextContent(
      'Sign-in timed out.',
    )
    expect(screen.queryByTestId('reauth-code-r1')).not.toBeInTheDocument()
  })

  it('refuses the sign-in link itself, with what to copy instead', () => {
    // The card hands out this link, so this link is what ends up in the
    // clipboard. Sending it cost a minute of a doomed token exchange and then
    // killed the card.
    const onAnswerQuestion = vi.fn()
    render(<ChatStream events={[reauthEvent()]} onAnswerQuestion={onAnswerQuestion} />)
    fireEvent.change(screen.getByTestId('reauth-code-r1'), {
      target: { value: AUTH_URL },
    })
    expect(screen.getByTestId('reauth-input-error-r1')).toHaveTextContent(
      /not the code/i,
    )
    expect(screen.getByTestId('reauth-submit-r1')).toBeDisabled()
    fireEvent.click(screen.getByTestId('reauth-submit-r1'))
    expect(onAnswerQuestion).not.toHaveBeenCalled()
  })

  it('carries the previous refusal onto the fresh card', () => {
    const event = {
      type: 'question_raised',
      id: 'r2',
      question: JSON.stringify({
        kind: 'reauth',
        authorize_url: AUTH_URL,
        reason: 'Claude sign-in expired. Sign in to continue.',
        error: 'That is the sign-in link, not the code.',
      }),
    } as ChatEvent
    render(<ChatStream events={[event]} onAnswerQuestion={vi.fn()} />)
    expect(screen.getByTestId('reauth-prior-error-r2')).toHaveTextContent(
      'That is the sign-in link, not the code.',
    )
    expect(screen.getByTestId('reauth-code-r2')).toBeInTheDocument()
  })
})


describe('ChatStream — warnings are for reading', () => {
  it('renders a warning row', () => {
    // Persisted from the day warnings existed, rendered by nothing: the live
    // frame went into a state array with no reader and the history kind had no
    // row, so "Sign-in did not complete" reached the database and never the
    // person it was written for (2026-08-18, task 0b5ef2ec).
    render(
      <ChatStream
        events={[{
          type: 'warning',
          message: 'Sign-in did not complete. Please try again.',
          code: 'reauth_failed',
        } as ChatEvent]}
      />,
    )
    expect(screen.getByTestId('event-warning')).toHaveTextContent(
      'Sign-in did not complete. Please try again.',
    )
    expect(screen.getByTestId('event-warning')).toHaveTextContent('reauth_failed')
  })
})


describe('ChatStream — the indicator distinguishes working from waiting', () => {
  // 2026-08-18, task 0b5ef2ec: the same bouncing "agent is thinking" was shown
  // for a turn mid-sentence and for a message that would never run. Thirty
  // minutes of it. Dispatched is not running, and the chat now says which.
  const turn: ChatEvent[] = [
    { type: 'user_message', id: 'p1', content: 'посмотри подписки', attachments: [] },
  ]

  it('says WAITING for an accepted turn whose runner has not started', () => {
    render(<ChatStream events={turn} turnPhase="running" turnStarted={false} />)
    expect(screen.getByTestId('chat-waiting-indicator')).toHaveTextContent(/queued/i)
    expect(screen.queryByTestId('chat-working-indicator')).not.toBeInTheDocument()
  })

  it('says WORKING once the runner really started', () => {
    render(
      <ChatStream
        events={[...turn, { type: 'text_delta', id: 'p1:text', text: 'смотрю' }]}
        turnPhase="running"
        turnStarted
      />,
    )
    expect(screen.getByTestId('chat-working-indicator')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-waiting-indicator')).not.toBeInTheDocument()
  })

  it('says neither while a card is parked on the human', () => {
    render(<ChatStream events={turn} turnPhase="awaiting" turnStarted={false} />)
    expect(screen.queryByTestId('chat-waiting-indicator')).not.toBeInTheDocument()
    expect(screen.queryByTestId('chat-working-indicator')).not.toBeInTheDocument()
  })

  it('says neither when nothing is in flight', () => {
    render(<ChatStream events={turn} turnPhase="idle" turnStarted={false} />)
    expect(screen.queryByTestId('chat-waiting-indicator')).not.toBeInTheDocument()
    expect(screen.queryByTestId('chat-working-indicator')).not.toBeInTheDocument()
  })

  it('keeps the old behaviour for a caller that cannot tell', () => {
    // Back-compat: undefined must not turn every running turn into "waiting".
    render(<ChatStream events={turn} turnPhase="running" />)
    expect(screen.getByTestId('chat-working-indicator')).toBeInTheDocument()
  })
})


// --------------------------------------------------------------------------- #
// Reaching the beginning of a long task.                                      #
//                                                                             #
// Before this, the chat rendered the last 500 rows and said nothing about the #
// rest. On 2026-08-21 a task with 684 rows opened on a raw tool result: the   #
// statement, the plan discussion, and the "continue" that sent the agent      #
// somewhere else were all above the window, and nothing on screen suggested   #
// they existed. These tests are about that being impossible now.              #
// --------------------------------------------------------------------------- #

const anEvent: ChatEvent = { type: 'text_delta', id: 't1', text: 'hello' }

describe('ChatStream — history boundary', () => {
  it('says how much history is above the window, and offers to fetch it', () => {
    render(
      <ChatStream events={[anEvent]} hasMoreBefore totalCount={684} />,
    )
    expect(screen.getByTestId('chat-history-more')).toBeInTheDocument()
    expect(screen.getByTestId('chat-history-count')).toHaveTextContent('684')
  })

  it('marks the start of the task once everything is loaded', () => {
    render(
      <ChatStream events={[anEvent]} hasMoreBefore={false} totalCount={1} />,
    )
    expect(screen.getByTestId('chat-history-start')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-history-more')).not.toBeInTheDocument()
  })

  it('says nothing at all on an empty transcript', () => {
    render(<ChatStream events={[]} />)
    expect(screen.queryByTestId('chat-history-start')).not.toBeInTheDocument()
    expect(screen.queryByTestId('chat-history-more')).not.toBeInTheDocument()
  })

  it('the button asks for a page', () => {
    const onLoadEarlier = vi.fn()
    render(
      <ChatStream
        events={[anEvent]}
        hasMoreBefore
        totalCount={684}
        onLoadEarlier={onLoadEarlier}
      />,
    )
    fireEvent.click(screen.getByText(/load earlier messages/i))
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
  })
})


describe('ChatStream — scrolling up loads more', () => {
  function scroller() {
    const el = screen.getByTestId('chat-stream-scroll')
    // jsdom gives every element zero geometry; the component reads these to
    // decide "near the top", so they have to be described explicitly.
    Object.defineProperty(el, 'scrollHeight', { value: 2000, configurable: true })
    Object.defineProperty(el, 'clientHeight', { value: 500, configurable: true })
    return el
  }

  it('reaching the top asks for a page with no click', () => {
    // Reading backwards through a long task should feel like scrolling, not
    // like operating a paginator.
    const onLoadEarlier = vi.fn()
    render(
      <ChatStream
        events={[anEvent]}
        hasMoreBefore
        totalCount={684}
        onLoadEarlier={onLoadEarlier}
      />,
    )
    const el = scroller()
    el.scrollTop = 10
    fireEvent.scroll(el)
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
  })

  it('does not ask twice while a page is still in flight', () => {
    const onLoadEarlier = vi.fn()
    render(
      <ChatStream
        events={[anEvent]}
        hasMoreBefore
        totalCount={684}
        onLoadEarlier={onLoadEarlier}
      />,
    )
    const el = scroller()
    el.scrollTop = 10
    fireEvent.scroll(el)
    fireEvent.scroll(el)
    fireEvent.scroll(el)
    expect(onLoadEarlier).toHaveBeenCalledTimes(1)
  })

  it('stays quiet when there is nothing above', () => {
    const onLoadEarlier = vi.fn()
    render(
      <ChatStream
        events={[anEvent]}
        hasMoreBefore={false}
        onLoadEarlier={onLoadEarlier}
      />,
    )
    const el = scroller()
    el.scrollTop = 0
    fireEvent.scroll(el)
    expect(onLoadEarlier).not.toHaveBeenCalled()
  })

  it('holds the reader in place when older rows arrive', () => {
    // Prepending grows the content ABOVE the reader. Without compensation the
    // line being read jumps by the height of whatever landed — and since the
    // load is automatic, it lurches with nothing the reader did to explain it.
    const onLoadEarlier = vi.fn()
    const { rerender } = render(
      <ChatStream
        events={[anEvent]}
        hasMoreBefore
        totalCount={684}
        onLoadEarlier={onLoadEarlier}
      />,
    )
    const el = scroller()
    el.scrollTop = 10
    fireEvent.scroll(el)
    // The page lands: content is taller, and the anchored distance from the
    // bottom (2000 - 10 = 1990) must be preserved.
    Object.defineProperty(el, 'scrollHeight', { value: 3200, configurable: true })
    rerender(
      <ChatStream
        events={[anEvent, { type: 'text_delta', id: 't2', text: 'older' }]}
        hasMoreBefore
        totalCount={684}
        onLoadEarlier={onLoadEarlier}
      />,
    )
    expect(el.scrollTop).toBe(3200 - 1990)
  })
})


// --------------------------------------------------------------------------- #
// Collapsing earlier turns.                                                   #
//                                                                             #
// A task with hundreds of rows is a list of asks and outcomes, not a flat     #
// stream. Collapsed rows always show WHAT was asked — hiding that would be    #
// the same silence as a window that hid the opening messages.                 #
// --------------------------------------------------------------------------- #

function conversation(turnCount: number): ChatEvent[] {
  const events: ChatEvent[] = []
  for (let i = 1; i <= turnCount; i += 1) {
    events.push({
      type: 'user_message', id: `t${i}`, content: `ask number ${i}`, attachments: [],
    })
    events.push({ type: 'text_delta', id: `t${i}`, text: `answer ${i}` })
    events.push({ type: 'turn_complete', duration_ms: 1 })
  }
  return events
}

describe('ChatStream — earlier turns collapse', () => {
  it('a short conversation is left alone', () => {
    render(<ChatStream events={conversation(2)} />)
    expect(screen.queryByTestId('chat-turn-collapsed')).not.toBeInTheDocument()
    expect(screen.getByText('answer 1')).toBeInTheDocument()
  })

  it('a long one keeps the last two turns open and folds the rest', () => {
    render(<ChatStream events={conversation(5)} />)
    expect(screen.getAllByTestId('chat-turn-collapsed')).toHaveLength(3)
    // The recent exchange is untouched…
    expect(screen.getByText('answer 5')).toBeInTheDocument()
    expect(screen.getByText('answer 4')).toBeInTheDocument()
    // …and the folded ones are gone from the stream but not from the page.
    expect(screen.queryByText('answer 1')).not.toBeInTheDocument()
    expect(screen.getByText('ask number 1')).toBeInTheDocument()
  })

  it('clicking a folded turn opens it', () => {
    render(<ChatStream events={conversation(5)} />)
    fireEvent.click(screen.getAllByTestId('chat-turn-collapsed')[0])
    expect(screen.getByText('answer 1')).toBeInTheDocument()
    expect(screen.getAllByTestId('chat-turn-collapsed')).toHaveLength(2)
  })

  it('an unfinished turn is never folded away', () => {
    // It is either still running or parked on a question. Either way it is the
    // thing the reader needs in front of them, however old it is.
    const events = conversation(5)
    events.push({
      type: 'user_message', id: 't6', content: 'and this one hangs', attachments: [],
    })
    events.push({ type: 'text_delta', id: 't6', text: 'answer 6' })
    // Turn 4 loses its terminal — an abandoned turn with no verdict. The
    // terminal carries no id of its own, so it is identified by position: the
    // turn_complete that follows "answer 4".
    let seenAnswer4 = false
    const withoutTerminal = events.filter((e) => {
      if (e.type === 'text_delta' && e.text === 'answer 4') {
        seenAnswer4 = true
        return true
      }
      if (seenAnswer4 && e.type === 'turn_complete') {
        seenAnswer4 = false
        return false
      }
      return true
    })
    render(<ChatStream events={withoutTerminal} />)
    expect(screen.getByText('answer 4')).toBeInTheDocument()
  })
})


describe('ChatStream — who is working, and what the turn left behind', () => {
  const user: ChatEvent = { type: 'user_message', id: 'p1', content: 'fix one defect', attachments: [] }
  const mentor = (variant: 'preparing' | 'reviewing' | 'improved', content: string, at?: number): ChatEvent => ({
    type: 'mentor_message', id: `mentor:p1:${variant}`, variant, content, at,
  })

  it('names the mentor, not a queue, while it reads before the agent starts', () => {
    // Task 6a5c67d4: 2 min 10 s of "Queued — waiting to start" while the mentor worked.
    render(
      <ChatStream
        events={[user, mentor('preparing', 'Mentor is reading…', Date.now() - 130_000)]}
        isStreaming turnPhase="running" turnStarted
      />,
    )
    const row = screen.getByTestId('chat-working-indicator')
    expect(row).toHaveAttribute('data-actor', 'mentor')
    expect(row).toHaveTextContent("Mentor is reading the project's knowledge for your request")
    expect(screen.getByTestId('chat-activity-elapsed')).toHaveTextContent(/^2:1\d$/)
    expect(screen.queryByTestId('chat-waiting-indicator')).not.toBeInTheDocument()
  })

  it('names the mentor while it reviews the finished work', () => {
    const text: ChatEvent = { type: 'text_delta', id: 'p1:t', text: 'done' }
    render(
      <ChatStream events={[user, text, mentor('reviewing', 'x', 1)]} isStreaming turnPhase="running" />,
    )
    expect(screen.getByTestId('chat-working-indicator')).toHaveTextContent('Mentor is reviewing the finished work')
  })

  it('draws no card for a phase announcement', () => {
    render(<ChatStream events={[user, mentor('preparing', 'Mentor is reading the project', 1)]} />)
    expect(screen.queryByText('Mentor is reading the project')).not.toBeInTheDocument()
  })

  it('draws no "N lines" row for the result of a question or plan card', () => {
    const orphan: ChatEvent = { type: 'tool_result', id: 'ask-1', content: 'a\nb\nc', isError: false, councilNotice: false }
    render(<ChatStream events={[user, orphan]} />)
    expect(screen.queryByText('3 lines')).not.toBeInTheDocument()
  })

  it("shows the mentor's guidance under its own name, collapsed, without repeating the request", () => {
    const legacy = 'fix one defect\n\n---\n[Mentor guidance — project conventions & knowledge to respect for this task]\n- reproduce first'
    render(<ChatStream events={[user, mentor('improved', legacy)]} />)
    const card = screen.getByTestId('event-mentor:p1:improved')
    expect(card).toHaveTextContent("Mentor's guidance for this task")
    expect(card).toHaveTextContent('reproduce first')
    expect(within(card).queryByText('fix one defect')).not.toBeInTheDocument()
    fireEvent.click(within(card).getByRole('button', { name: 'Show all' }))
    expect(within(card).getByRole('button', { name: 'Show less' })).toBeInTheDocument()
  })

  it('lets the reader open the plan the mentor approved', () => {
    const approved: ChatEvent = {
      type: 'question_raised', id: 'qa',
      question: JSON.stringify({ kind: 'plan_auto_approved', plan: '# Step one\nreproduce', reason: 'Reproduces first: ok' }),
    }
    render(<ChatStream events={[user, approved]} />)
    expect(screen.getByText('Reproduces first: ok')).toBeInTheDocument()
    expect(screen.queryByText('Step one')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Show plan' }))
    expect(screen.getByText('Step one')).toBeInTheDocument()
  })
})
