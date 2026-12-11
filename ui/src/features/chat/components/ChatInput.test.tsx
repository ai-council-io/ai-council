import { describe, it, expect, vi, beforeEach } from 'vitest'
import {
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { toast } from 'sonner'
import { ChatInput } from './ChatInput'
import { CLIPBOARD_IMAGE_HINT } from '@/lib/clipboard'
import { useDraftStore } from '@/stores/draft-store'
import type { SendResult } from '@/lib/send-result'
import type { Attachment } from '../types'

vi.mock('sonner', () => ({
  toast: { info: vi.fn(), error: vi.fn() },
}))

function _firePaste(
  target: Element,
  entries: Array<{ type: string; file: File | null }>,
): boolean {
  const items = entries.map((e) => ({
    type: e.type,
    getAsFile: () => e.file,
  }))
  const list = Object.assign([...items], { length: items.length })
  const event = createEvent.paste(target, {})
  Object.defineProperty(event, 'clipboardData', {
    value: { items: list, types: entries.map((e) => e.type) },
    writable: false,
  })
  return fireEvent(target, event)
}

/** Fire a paste whose clipboard holds only a `file://` URL (no image item),
 *  mirroring Telegram-on-macOS "copy image" — a `getData`-backed clipboard. */
function _firePasteFileUrl(target: Element, url: string): boolean {
  const event = createEvent.paste(target, {})
  Object.defineProperty(event, 'clipboardData', {
    value: {
      items: Object.assign([] as unknown[], { length: 0 }),
      types: ['text/uri-list'],
      getData: (t: string) => (t === 'text/uri-list' ? url : ''),
    },
    writable: false,
  })
  return fireEvent(target, event)
}

const TELEGRAM_FILE_URL =
  'file:///Users/wirbi/Library/Group%20Containers/6N38VWS5BX.ru.keepcoder.Telegram/postbox/media/telegram-cloud-photo-size-2-5330013226059635430-y.jpg'

/** An image File with valid metadata whose bytes are unreadable — mirrors what
 *  Safari hands back for a Telegram "copy image" (NotReadableError on read). */
function _makeUnreadableImage(name = 'telegram.jpg'): File {
  const f = new File(['x'.repeat(16)], name, { type: 'image/jpeg' })
  Object.defineProperty(f, 'slice', {
    value: () => ({
      arrayBuffer: () =>
        Promise.reject(new DOMException('unreadable', 'NotReadableError')),
    }),
  })
  return f
}

/** Fire a paste whose `clipboardData.items` mimics Safari/WebKit's
 *  DataTransferItemList: indexed access + `length`, but NOT iterable
 *  (no `Symbol.iterator`). A `for...of` over this throws — so this guards
 *  against reintroducing for-of, which silently breaks paste in Safari. */
function _firePasteNonIterable(
  target: Element,
  entries: Array<{ type: string; file: File | null }>,
): boolean {
  const list: Record<number, unknown> & { length: number } = {
    length: entries.length,
  }
  entries.forEach((e, i) => {
    list[i] = { type: e.type, getAsFile: () => e.file }
  })
  const event = createEvent.paste(target, {})
  Object.defineProperty(event, 'clipboardData', {
    value: { items: list, types: entries.map((e) => e.type) },
    writable: false,
  })
  return fireEvent(target, event)
}

beforeEach(() => {
  vi.mocked(toast.info).mockClear()
  vi.mocked(toast.error).mockClear()
  useDraftStore.getState().reset()
})

type OnSend = (message: string, langSuffix: string, attachments?: Attachment[]) => Promise<SendResult>
/** The server took it. Typed as `onSend` is, so a mock built on it records its arguments. */
const taken: OnSend = () => Promise.resolve({ ok: true })
/** The server said no, and why. */
const refused = (reason: string) => (): Promise<SendResult> => Promise.resolve({ ok: false, reason })

const defaultProps = {
  onSend: vi.fn(taken),
  onClear: vi.fn(),
  onCancel: vi.fn(),
}

describe('ChatInput — drafts are scoped to their conversation', () => {
  const PLACEHOLDER = 'Ask about architecture...'

  it('does not carry a draft into another conversation, and gives it back on return', () => {
    const { rerender } = render(
      <ChatInput {...defaultProps} conversationId="conv-a" />,
    )
    fireEvent.change(screen.getByPlaceholderText(PLACEHOLDER), {
      target: { value: 'half-written question for A' },
    })

    rerender(<ChatInput {...defaultProps} conversationId="conv-b" />)
    expect(screen.getByPlaceholderText(PLACEHOLDER)).toHaveValue('')

    rerender(<ChatInput {...defaultProps} conversationId="conv-a" />)
    expect(screen.getByPlaceholderText(PLACEHOLDER)).toHaveValue(
      'half-written question for A',
    )
  })

  it('keeps the "New chat" draft apart from a real conversation', () => {
    const { rerender } = render(<ChatInput {...defaultProps} />)
    fireEvent.change(screen.getByPlaceholderText(PLACEHOLDER), {
      target: { value: 'draft with no conversation yet' },
    })

    rerender(<ChatInput {...defaultProps} conversationId="conv-a" />)
    expect(screen.getByPlaceholderText(PLACEHOLDER)).toHaveValue('')
  })

  it('clears the draft after the server took the message', async () => {
    render(<ChatInput {...defaultProps} conversationId="conv-a" />)
    const textarea = screen.getByPlaceholderText(PLACEHOLDER)

    fireEvent.change(textarea, { target: { value: 'sent message' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })

    await waitFor(() => expect(textarea).toHaveValue(''))
    expect(useDraftStore.getState().draftsByKey['chat:conv-a']).toBeUndefined()
  })

  it('keeps the draft, and says why, when the server refuses the message', async () => {
    const reason = "You can read this project's AI Chat but not write in it."
    render(<ChatInput {...defaultProps} onSend={refused(reason)} conversationId="conv-a" />)
    const textarea = screen.getByPlaceholderText(PLACEHOLDER)

    fireEvent.change(textarea, { target: { value: 'could not be sent' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })

    expect(await screen.findByRole('alert')).toHaveTextContent(reason)
    expect(textarea).toHaveValue('could not be sent')
    expect(useDraftStore.getState().draftsByKey['chat:conv-a']?.text).toBe('could not be sent')
  })

  // Convention: nothing leaves the composer until the server has taken it. While the answer is
  // outstanding the text stays where it was typed, and a second Enter cannot send it twice.
  it('holds the text, and refuses a second send, until the server answers', async () => {
    let answer!: (r: SendResult) => void
    const onSend = vi.fn(() => new Promise<SendResult>((resolve) => { answer = resolve }))
    render(<ChatInput {...defaultProps} onSend={onSend} conversationId="conv-a" />)
    const textarea = screen.getByPlaceholderText(PLACEHOLDER)

    fireEvent.change(textarea, { target: { value: 'waiting' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })
    expect(onSend).toHaveBeenCalledTimes(1)
    expect(textarea).toHaveValue('waiting')

    answer({ ok: true })
    await waitFor(() => expect(textarea).toHaveValue(''))
  })

  it("says a refusal only in the conversation it happened in", async () => {
    const { rerender } = render(
      <ChatInput {...defaultProps} onSend={refused('nope')} conversationId="conv-a" />,
    )
    const textarea = screen.getByPlaceholderText(PLACEHOLDER)
    fireEvent.change(textarea, { target: { value: 'x' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })
    await screen.findByRole('alert')

    rerender(<ChatInput {...defaultProps} onSend={refused('nope')} conversationId="conv-b" />)
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('ChatInput', () => {
  it('renders textarea and send button', () => {
    render(<ChatInput {...defaultProps} />)
    expect(screen.getByPlaceholderText('Ask about architecture...')).toBeInTheDocument()
  })

  it('send button is disabled when textarea is empty', () => {
    render(<ChatInput {...defaultProps} />)
    const buttons = screen.getAllByRole('button')
    const sendButton = buttons[buttons.length - 1]
    expect(sendButton).toBeDisabled()
  })

  it('calls onSend with message on Enter', async () => {
    const onSend = vi.fn(taken)
    render(<ChatInput {...defaultProps} onSend={onSend} />)
    const textarea = screen.getByPlaceholderText('Ask about architecture...') as HTMLTextAreaElement

    fireEvent.change(textarea, { target: { value: '  hello world  ' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })

    expect(onSend).toHaveBeenCalledWith('hello world', '', undefined)
    // The composer clears once the send is taken — after the promise, so wait for it here rather
    // than let the update land after the test has ended.
    await waitFor(() => expect(textarea.value).toBe(''))
  })

  it('does not send on Shift+Enter', () => {
    const onSend = vi.fn(taken)
    render(<ChatInput {...defaultProps} onSend={onSend} />)
    const textarea = screen.getByPlaceholderText('Ask about architecture...')

    fireEvent.change(textarea, { target: { value: 'hello' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: true })

    expect(onSend).not.toHaveBeenCalled()
  })

  it('clears textarea after sending', async () => {
    const onSend = vi.fn(taken)
    render(<ChatInput {...defaultProps} onSend={onSend} />)
    const textarea = screen.getByPlaceholderText('Ask about architecture...') as HTMLTextAreaElement

    fireEvent.change(textarea, { target: { value: 'test' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })

    await waitFor(() => expect(textarea.value).toBe(''))
  })

  it('shows clear button when hasMessages is true', () => {
    render(<ChatInput {...defaultProps} hasMessages={true} />)
    const buttons = screen.getAllByRole('button')
    // clear + language + send = at least 2 buttons
    expect(buttons.length).toBeGreaterThanOrEqual(2)
  })

  it('shows connecting placeholder when disabled', () => {
    render(<ChatInput {...defaultProps} disabled={true} />)
    const textarea = screen.getByPlaceholderText('Connecting to Claude Code...')
    expect(textarea).toBeDisabled()
  })

  it('shows stop button when streaming', () => {
    render(<ChatInput {...defaultProps} isStreaming={true} />)
    const stopButton = screen.getByTitle('Stop generation')
    expect(stopButton).toBeInTheDocument()
  })

  it('takes a message while the answer runs: the field stays open and Send sits beside Stop', async () => {
    const onSend = vi.fn(taken)
    const onCancel = vi.fn()
    render(<ChatInput {...defaultProps} onSend={onSend} onCancel={onCancel} isStreaming={true} />)
    const textarea = screen.getByPlaceholderText('Say it now, mid-turn…') as HTMLTextAreaElement
    expect(textarea).toBeEnabled()
    expect(screen.getByTitle('Attach files')).toBeEnabled()
    expect(screen.getByTestId('chat-input-turn-hint')).toHaveTextContent('A message sent now joins this answer')

    fireEvent.change(textarea, { target: { value: 'also check rag' } })
    fireEvent.click(screen.getByTitle('Send now — Claude reads it at its next step'))
    expect(onSend).toHaveBeenCalledWith('also check rag', '', undefined)
    await waitFor(() => expect(textarea.value).toBe(''))

    fireEvent.click(screen.getByTitle('Stop generation'))
    expect(onCancel).toHaveBeenCalledTimes(1)
  })

  it('keeps a message refused mid-answer where it was typed', async () => {
    const onSend = vi.fn(refused('Every chat session this tab may open is busy.'))
    render(<ChatInput {...defaultProps} onSend={onSend} isStreaming={true} />)
    const textarea = screen.getByPlaceholderText('Say it now, mid-turn…') as HTMLTextAreaElement

    fireEvent.change(textarea, { target: { value: 'later' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })

    expect(await screen.findByRole('alert')).toHaveTextContent('Every chat session this tab may open is busy.')
    expect(textarea.value).toBe('later')
  })

  it('does not clear textarea when the send is refused', async () => {
    const onSend = vi.fn(refused('Message too long'))
    render(<ChatInput {...defaultProps} onSend={onSend} />)
    const textarea = screen.getByPlaceholderText('Ask about architecture...') as HTMLTextAreaElement

    fireEvent.change(textarea, { target: { value: 'test message' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })

    await screen.findByRole('alert')
    expect(onSend).toHaveBeenCalled()
    expect(textarea.value).toBe('test message')
  })

  it('pastes a screenshot from the clipboard as an image attachment', async () => {
    const onSend = vi.fn(taken)
    render(<ChatInput {...defaultProps} onSend={onSend} />)
    const textarea = screen.getByPlaceholderText(
      'Ask about architecture...',
    ) as HTMLTextAreaElement
    const file = new File(['png-bytes'], 'screenshot.png', { type: 'image/png' })

    _firePaste(textarea, [{ type: 'image/png', file }])

    // addFiles runs FileReader async; wait for the inline image preview to render.
    const preview = await screen.findByAltText('screenshot.png')
    expect(preview).toBeInTheDocument()
    expect((preview as HTMLImageElement).src).toContain('data:image/png;base64,')

    fireEvent.change(textarea, { target: { value: 'look at this' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })
    await waitFor(() => expect(textarea.value).toBe(''))

    expect(onSend).toHaveBeenCalledTimes(1)
    const [text, lang, sentAttachments] = onSend.mock.calls[0]
    expect(text).toBe('look at this')
    expect(lang).toBe('')
    const attachments = sentAttachments ?? []
    expect(attachments).toHaveLength(1)
    expect(attachments[0]).toMatchObject({
      type: 'image',
      mimeType: 'image/png',
      name: 'screenshot.png',
    })
    expect(typeof attachments[0].data).toBe('string')
    expect(attachments[0].data.length).toBeGreaterThan(0)
  })

  it('pasting plain text does not produce an attachment', async () => {
    const onSend = vi.fn(taken)
    render(<ChatInput {...defaultProps} onSend={onSend} />)
    const textarea = screen.getByPlaceholderText(
      'Ask about architecture...',
    ) as HTMLTextAreaElement

    _firePaste(textarea, [{ type: 'text/plain', file: null }])

    fireEvent.change(textarea, { target: { value: 'plain text' } })
    fireEvent.keyDown(textarea, { key: 'Enter', shiftKey: false })
    await waitFor(() => expect(textarea.value).toBe(''))

    expect(onSend).toHaveBeenCalledWith('plain text', '', undefined)
    expect(toast.info).not.toHaveBeenCalled()
  })

  it('pasting an image as a file:// link (Telegram on macOS) shows a hint, not a silent no-op', () => {
    render(<ChatInput {...defaultProps} />)
    const textarea = screen.getByPlaceholderText(
      'Ask about architecture...',
    ) as HTMLTextAreaElement

    const handled = _firePasteFileUrl(textarea, TELEGRAM_FILE_URL)

    // The handler called preventDefault → the raw path is not inserted.
    expect(handled).toBe(false)
    expect(toast.info).toHaveBeenCalledWith(CLIPBOARD_IMAGE_HINT)
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })

  it('shows the hint and attaches nothing when a pasted image cannot be read (Safari + Telegram sandbox)', async () => {
    render(<ChatInput {...defaultProps} />)
    const textarea = screen.getByPlaceholderText(
      'Ask about architecture...',
    ) as HTMLTextAreaElement

    _firePaste(textarea, [{ type: 'image/jpeg', file: _makeUnreadableImage() }])

    await waitFor(() =>
      expect(toast.info).toHaveBeenCalledWith(CLIPBOARD_IMAGE_HINT),
    )
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })

  it('pasting a non-image file:// link does not trigger the image hint', () => {
    render(<ChatInput {...defaultProps} />)
    const textarea = screen.getByPlaceholderText(
      'Ask about architecture...',
    ) as HTMLTextAreaElement

    _firePasteFileUrl(textarea, 'file:///Users/wirbi/notes/todo.txt')

    expect(toast.info).not.toHaveBeenCalled()
  })

  it('captures a pasted image when clipboardData.items is not iterable (Safari/WebKit)', async () => {
    // Regression: Safari's DataTransferItemList has no Symbol.iterator, so a
    // for-of over it throws and the Telegram image never pastes. The handler
    // must use an indexed loop.
    render(<ChatInput {...defaultProps} />)
    const textarea = screen.getByPlaceholderText(
      'Ask about architecture...',
    ) as HTMLTextAreaElement
    const file = new File(['jpg-bytes'], 'telegram.jpg', { type: 'image/jpeg' })

    _firePasteNonIterable(textarea, [{ type: 'image/jpeg', file }])

    const preview = await screen.findByAltText('telegram.jpg')
    expect(preview).toBeInTheDocument()
    expect(toast.info).not.toHaveBeenCalled()
  })

  it('accept attribute permits Office formats (.docx, .doc, .xlsx, .xls, .pptx, .ppt, .rtf, .odt)', () => {
    // macOS NSOpenPanel strictly filters by `accept`; without these extensions
    // the native picker hides docx files entirely on Mac. MIME-only filtering
    // is insufficient because Safari/Chrome on macOS often report
    // `File.type` as `application/octet-stream` or empty for .docx.
    const { container } = render(<ChatInput {...defaultProps} />)
    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement | null
    expect(fileInput).not.toBeNull()
    const accept = fileInput!.getAttribute('accept') ?? ''
    for (const ext of ['.docx', '.doc', '.xlsx', '.xls', '.pptx', '.ppt', '.rtf', '.odt']) {
      expect(accept).toContain(ext)
    }
    expect(accept).toContain('application/vnd.openxmlformats-officedocument.wordprocessingml.document')
  })
})
