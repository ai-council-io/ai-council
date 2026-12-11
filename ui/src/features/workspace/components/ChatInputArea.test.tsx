import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ChatInputArea } from './ChatInputArea'
import { useDraftStore } from '@/stores/draft-store'


beforeEach(() => {
  useDraftStore.getState().reset()
  localStorage.clear()
})


describe('ChatInputArea — drafts are scoped to their task', () => {
  it('does not carry a draft into another task, and gives it back on return', () => {
    const { rerender } = render(<ChatInputArea taskId="task-1" />)
    const textarea = screen.getByRole('textbox')

    fireEvent.change(textarea, { target: { value: 'half-written for task 1' } })

    rerender(<ChatInputArea taskId="task-2" />)
    expect(screen.getByRole('textbox')).toHaveValue('')

    rerender(<ChatInputArea taskId="task-1" />)
    expect(screen.getByRole('textbox')).toHaveValue('half-written for task 1')
  })
})


describe('ChatInputArea — header strip', () => {
  it('says the composer is ready, with no numbered console breadcrumb', () => {
    render(<ChatInputArea />)
    expect(screen.queryByText(/02 \//)).not.toBeInTheDocument()
    expect(screen.getByTestId('chat-input-status')).toHaveTextContent(/^Ready$/)
  })

  it('says the agent is working while a turn streams', () => {
    render(<ChatInputArea isStreaming />)
    expect(screen.getByTestId('chat-input-status')).toHaveTextContent(/^Agent is working$/)
  })

  it('types at 16px on a phone so iOS does not zoom the page on focus', () => {
    render(<ChatInputArea />)
    const ta = screen.getByTestId('chat-input-textarea')
    expect(ta.className).toMatch(/\btext-base\b/)
    expect(ta.className).toMatch(/\bsm:text-sm\b/)
  })
})


describe('ChatInputArea — Stop button (top-right, only while streaming)', () => {
  it('does NOT render Stop when not streaming', () => {
    render(<ChatInputArea />)
    expect(screen.queryByTestId('chat-input-stop')).not.toBeInTheDocument()
  })

  it('renders Stop top-right when isStreaming=true', () => {
    render(<ChatInputArea isStreaming />)
    expect(screen.getByTestId('chat-input-stop')).toBeInTheDocument()
  })

  it('fires onStop when Stop is clicked', () => {
    const onStop = vi.fn()
    render(<ChatInputArea isStreaming onStop={onStop} />)
    fireEvent.click(screen.getByTestId('chat-input-stop'))
    expect(onStop).toHaveBeenCalledOnce()
  })

  it('does not crash when onStop is undefined and Stop is clicked', () => {
    render(<ChatInputArea isStreaming />)
    expect(() =>
      fireEvent.click(screen.getByTestId('chat-input-stop')),
    ).not.toThrow()
  })
})


describe('ChatInputArea — textarea + Send', () => {
  it('Send is disabled when textarea is empty', () => {
    render(<ChatInputArea />)
    const send = screen.getByTestId('chat-input-send')
    expect(send).toBeDisabled()
  })

  it('Send is disabled when textarea is whitespace-only', () => {
    render(<ChatInputArea />)
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: '   \n  ' } })
    expect(screen.getByTestId('chat-input-send')).toBeDisabled()
  })

  it('Send becomes enabled once non-whitespace text is typed', () => {
    render(<ChatInputArea />)
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'hi' } })
    expect(screen.getByTestId('chat-input-send')).not.toBeDisabled()
  })

  it('Send fires onSendMessage with trimmed text + empty attachments and clears the textarea', async () => {
    const onSendMessage = vi.fn()
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId(
      'chat-input-textarea',
    ) as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: '  hello world  ' } })
    fireEvent.click(screen.getByTestId('chat-input-send'))
    expect(onSendMessage).toHaveBeenCalledExactlyOnceWith('hello world', [])
    // A caller that reports nothing keeps the old fire-and-forget contract.
    await waitFor(() => expect(ta.value).toBe(''))
  })

  it('keeps the draft when the send is refused — the text has no other copy', async () => {
    const onSendMessage = vi.fn().mockResolvedValue({
      ok: false, reason: 'Could not send the message. Try again.',
    })
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId(
      'chat-input-textarea',
    ) as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: 'do not lose me' } })
    fireEvent.click(screen.getByTestId('chat-input-send'))
    await waitFor(() =>
      expect(screen.getByTestId('chat-input-send')).not.toBeDisabled(),
    )
    expect(ta.value).toBe('do not lose me')
  })

  it('clears the draft only once the server has taken the message', async () => {
    let confirm!: (r: { ok: true }) => void
    const onSendMessage = vi.fn().mockReturnValue(
      new Promise<{ ok: true }>((resolve) => { confirm = resolve }),
    )
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId(
      'chat-input-textarea',
    ) as HTMLTextAreaElement
    fireEvent.change(ta, { target: { value: 'in flight' } })
    fireEvent.click(screen.getByTestId('chat-input-send'))

    // Un-acked: the text is still the user's, and a second Enter is refused.
    expect(ta.value).toBe('in flight')
    expect(screen.getByTestId('chat-input-send')).toBeDisabled()
    expect(ta).toBeDisabled()

    await act(async () => { confirm({ ok: true }) })
    await waitFor(() => expect(ta.value).toBe(''))
  })

  it('Send is ENABLED while isStreaming and the button reads "interject"', async () => {
    const onSendMessage = vi.fn()
    render(<ChatInputArea isStreaming onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId('chat-input-textarea')
    // The textarea stays editable while a turn streams (type-ahead).
    expect(ta).not.toBeDisabled()
    fireEvent.change(ta, { target: { value: 'next thing' } })
    const send = screen.getByTestId('chat-input-send')
    expect(send).not.toBeDisabled()
    expect(send).toHaveTextContent(/interject/i)
    await act(async () => { fireEvent.click(send) })
    expect(onSendMessage).toHaveBeenCalledExactlyOnceWith('next thing', [])
  })

  it('Send reads "send" (not "interject") when not streaming', () => {
    render(<ChatInputArea />)
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'hi' } })
    expect(screen.getByTestId('chat-input-send')).toHaveTextContent(/send/i)
  })
})


describe('ChatInputArea — keyboard shortcuts', () => {
  it('Enter (no shift) submits the draft', async () => {
    const onSendMessage = vi.fn()
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'msg' } })
    await act(async () => {
      fireEvent.keyDown(ta, { key: 'Enter', shiftKey: false })
    })
    expect(onSendMessage).toHaveBeenCalledExactlyOnceWith('msg', [])
  })

  it('Shift+Enter does NOT submit (newline insertion is browser default)', () => {
    const onSendMessage = vi.fn()
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'line1' } })
    fireEvent.keyDown(ta, { key: 'Enter', shiftKey: true })
    expect(onSendMessage).not.toHaveBeenCalled()
  })

  it('Enter on empty draft does NOT call onSendMessage', () => {
    const onSendMessage = vi.fn()
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.keyDown(ta, { key: 'Enter', shiftKey: false })
    expect(onSendMessage).not.toHaveBeenCalled()
  })
})


describe('ChatInputArea — disabled state', () => {
  it('disables textarea + Send when disabled=true', () => {
    render(<ChatInputArea disabled />)
    expect(screen.getByTestId('chat-input-textarea')).toBeDisabled()
    expect(screen.getByTestId('chat-input-send')).toBeDisabled()
  })

  it('shows an unavailable placeholder when disabled=true', () => {
    render(<ChatInputArea disabled />)
    const ta = screen.getByTestId(
      'chat-input-textarea',
    ) as HTMLTextAreaElement
    expect(ta.placeholder).toMatch(/unavailable/i)
  })

  // The field is one row tall. A placeholder that wraps on a phone gives the EMPTY field its
  // own scrollbar (24 px measured at 375 px, ADR-209) — e2e/mobile.spec.ts measures only the
  // state the smoke's first task happens to be in, so every state is held here. The bound is
  // the longest placeholder measured to fit one line at 375 px: 'Say it now, mid-turn…'.
  it('every placeholder fits one line on a phone', async () => {
    const PHONE_ONE_LINE_CHARS = 'Say it now, mid-turn…'.length
    const placeholderOf = () =>
      (screen.getByTestId('chat-input-textarea') as HTMLTextAreaElement).placeholder
    const seen: string[] = []

    const disabled = render(<ChatInputArea disabled />)
    seen.push(placeholderOf())
    disabled.unmount()
    const streaming = render(<ChatInputArea isStreaming />)
    seen.push(placeholderOf())
    streaming.unmount()
    let release: (r: { ok: true }) => void = () => {}
    const onSendMessage = vi.fn(() => new Promise<{ ok: true }>((r) => { release = r }))
    render(<ChatInputArea onSendMessage={onSendMessage} />)
    seen.push(placeholderOf())
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'hello' } })
    fireEvent.keyDown(ta, { key: 'Enter', shiftKey: false })
    await waitFor(() => expect(placeholderOf()).toMatch(/sending/i))
    seen.push(placeholderOf())
    await act(async () => { release({ ok: true }) })

    expect(new Set(seen).size, 'all four states were rendered').toBe(4)
    for (const text of seen) {
      expect(text.length, `"${text}" wraps on a phone`).toBeLessThanOrEqual(PHONE_ONE_LINE_CHARS)
    }
  })

  it('tells the user a mid-turn message reaches the worker now', () => {
    render(<ChatInputArea isStreaming />)
    const ta = screen.getByTestId(
      'chat-input-textarea',
    ) as HTMLTextAreaElement
    // The old copy promised a queue ("runs after this turn"), which is what
    // the behaviour used to be and is now exactly wrong.
    expect(ta.placeholder).toMatch(/mid-turn/i)
    expect(ta.placeholder).not.toMatch(/queue|after this turn/i)
    // And the textarea is editable, unlike hard-disabled.
    expect(ta).not.toBeDisabled()
  })
})
