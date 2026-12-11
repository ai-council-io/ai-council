/**
 * ChatInputArea drag-drop + attachment chip tests (T6.10.h).
 *
 * Tests cover:
 *   * Paperclip-button file picker stages a chip in 'uploading' then
 *     'ready' state.
 *   * Drop event onto the input pane stages a chip likewise.
 *   * Failed upload yields a chip in 'error' state with the server detail
 *     surfaced as title.
 *   * Send-button gating: blocked while any chip is uploading; enabled
 *     after upload completes even when the textarea is empty.
 *   * onSendMessage receives the ready chips' paths in second arg.
 *   * Chips clear after send; error chips persist.
 *   * Header status badge cycles through ready / uploading / attached /
 *     error / streaming.
 *
 * The upload hook is mocked so tests stay hermetic.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import {
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'
import { toast } from 'sonner'
import { ChatInputArea } from './ChatInputArea'
import { CLIPBOARD_IMAGE_HINT } from '@/lib/clipboard'
import { useDraftStore } from '@/stores/draft-store'

const uploadMock = vi.fn()

vi.mock('../api/use-attachment-upload', () => ({
  useAttachmentUpload: () => ({ upload: uploadMock }),
}))

vi.mock('sonner', () => ({
  toast: { info: vi.fn(), error: vi.fn() },
}))

beforeEach(() => {
  uploadMock.mockReset()
  vi.mocked(toast.info).mockClear()
  vi.mocked(toast.error).mockClear()
  useDraftStore.getState().reset()
})


function _makeFile(name: string, content = 'data', mime = 'text/plain'): File {
  return new File([content], name, { type: mime })
}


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


/** Dispatch a paste event with a synthetic DataTransfer-like clipboardData.
 *
 *  jsdom's ClipboardEvent constructor does not accept ``clipboardData``
 *  (it's read-only on the native event), so we build the event via
 *  ``createEvent.paste`` and override the property before firing.  Items
 *  match the ``DataTransferItem`` shape the production handler reads
 *  (``.type`` + ``.getAsFile()``) and the list mimics ``DataTransferItemList``
 *  with ``length`` + indexed access — which is what the indexed for-loop
 *  in the handler relies on.
 */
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


describe('ChatInputArea — paperclip upload', () => {
  it('renders the paperclip button (T6.10.h)', () => {
    render(<ChatInputArea taskId="task-1" />)
    expect(screen.getByTestId('chat-input-attach')).toBeInTheDocument()
  })

  it('paperclip is disabled when taskId is empty (uploads unavailable)', () => {
    render(<ChatInputArea />)
    expect(screen.getByTestId('chat-input-attach')).toBeDisabled()
  })

  it('paperclip is disabled while streaming', () => {
    render(<ChatInputArea taskId="task-1" isStreaming />)
    expect(screen.getByTestId('chat-input-attach')).toBeDisabled()
  })

  it('selecting a file stages an uploading chip then a ready chip', async () => {
    // Defer the upload promise so we can observe the 'uploading' state
    // synchronously after the change event, before resolving.
    let resolveUpload: ((v: unknown) => void) | null = null
    uploadMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveUpload = resolve
        }),
    )
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    const file = _makeFile('x.png', 'data', 'image/png')
    fireEvent.change(input, { target: { files: [file] } })

    // Initially uploading.
    const chip = screen.getByTestId('chat-input-chip')
    expect(chip.dataset.chipState).toBe('uploading')

    // Resolve → flips to 'ready'.
    resolveUpload!({
      path: '/var/lib/council-agent/dev/task-1/.attachments/abc-x.png',
      storedFilename: 'abc-x.png',
      sizeBytes: 4,
      originalFilename: 'x.png',
      mimeType: 'image/png',
    })
    await waitFor(() => {
      expect(
        screen.getByTestId('chat-input-chip').dataset.chipState,
      ).toBe('ready')
    })
    expect(uploadMock).toHaveBeenCalledWith('task-1', file)
  })

  it('upload failure yields a chip in error state with the server detail', async () => {
    uploadMock.mockRejectedValueOnce(
      Object.assign(new Error('agent rejected: too big'), {
        status: 502,
        detail: 'agent rejected: too big',
      }),
    )
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, {
      target: { files: [_makeFile('big.bin', 'lots of bytes')] },
    })

    await waitFor(() => {
      const chip = screen.getByTestId('chat-input-chip')
      expect(chip.dataset.chipState).toBe('error')
    })
    const chip = screen.getByTestId('chat-input-chip')
    expect(chip.title).toContain('big.bin')
    expect(chip.title).toContain('agent rejected: too big')
  })

  it('client-side cap rejects oversize files before calling upload', () => {
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    // 26 MiB synthetic blob — over the 25 MiB UI cap.
    const oversize = new File(
      [new Uint8Array(26 * 1024 * 1024)],
      'huge.bin',
      { type: 'application/octet-stream' },
    )
    fireEvent.change(input, { target: { files: [oversize] } })
    const chip = screen.getByTestId('chat-input-chip')
    expect(chip.dataset.chipState).toBe('error')
    expect(chip.title).toContain('byte limit')
    expect(uploadMock).not.toHaveBeenCalled()
  })
})


describe('ChatInputArea — drag-drop overlay', () => {
  it('shows the drop overlay when files are dragged over', () => {
    render(<ChatInputArea taskId="task-1" />)
    const pane = screen.getByTestId('chat-input-area')
    fireEvent.dragEnter(pane, {
      dataTransfer: { types: ['Files'] },
    })
    expect(screen.getByTestId('chat-input-drop-overlay')).toBeInTheDocument()
  })

  it('ignores in-page text drags (no overlay)', () => {
    render(<ChatInputArea taskId="task-1" />)
    const pane = screen.getByTestId('chat-input-area')
    fireEvent.dragEnter(pane, {
      dataTransfer: { types: ['text/plain'] },
    })
    expect(
      screen.queryByTestId('chat-input-drop-overlay'),
    ).not.toBeInTheDocument()
  })

  it('drop triggers upload + clears overlay', async () => {
    uploadMock.mockResolvedValueOnce({
      path: '/var/lib/council-agent/dev/task-1/.attachments/xy-x.png',
      storedFilename: 'xy-x.png',
      sizeBytes: 4,
      originalFilename: 'x.png',
      mimeType: 'image/png',
    })
    render(<ChatInputArea taskId="task-1" />)
    const pane = screen.getByTestId('chat-input-area')
    const file = _makeFile('x.png', 'data', 'image/png')
    fireEvent.dragEnter(pane, { dataTransfer: { types: ['Files'] } })
    fireEvent.drop(pane, {
      dataTransfer: { files: [file], types: ['Files'] },
    })
    await waitFor(() => {
      expect(uploadMock).toHaveBeenCalledOnce()
    })
    expect(
      screen.queryByTestId('chat-input-drop-overlay'),
    ).not.toBeInTheDocument()
  })

  it('drop with no taskId is a no-op', async () => {
    render(<ChatInputArea />)
    const pane = screen.getByTestId('chat-input-area')
    fireEvent.drop(pane, {
      dataTransfer: { files: [_makeFile('x.png')], types: ['Files'] },
    })
    expect(uploadMock).not.toHaveBeenCalled()
  })
})


describe('ChatInputArea — send gating with attachments', () => {
  it('Send is disabled while any chip is uploading', async () => {
    let resolveUpload: ((value: unknown) => void) | null = null
    uploadMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveUpload = resolve
        }),
    )
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('x.png')] } })
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'hi' } })
    expect(screen.getByTestId('chat-input-send')).toBeDisabled()
    // Resolve to unblock send.
    resolveUpload!({
      path: '/p',
      storedFilename: 'x.png',
      sizeBytes: 4,
      originalFilename: 'x.png',
      mimeType: '',
    })
    await waitFor(() => {
      expect(screen.getByTestId('chat-input-send')).not.toBeDisabled()
    })
  })

  it('Send is enabled with attachments only (no text)', async () => {
    uploadMock.mockResolvedValueOnce({
      path: '/p',
      storedFilename: 'x.png',
      sizeBytes: 4,
      originalFilename: 'x.png',
      mimeType: '',
    })
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('x.png')] } })
    await waitFor(() => {
      const chip = screen.getByTestId('chat-input-chip')
      expect(chip.dataset.chipState).toBe('ready')
    })
    expect(screen.getByTestId('chat-input-send')).not.toBeDisabled()
  })

  it('onSendMessage receives ready chip paths in second arg', async () => {
    uploadMock
      .mockResolvedValueOnce({
        path: '/abs/a.png',
        storedFilename: 'a-img.png',
        sizeBytes: 4,
        originalFilename: 'a.png',
        mimeType: 'image/png',
      })
      .mockResolvedValueOnce({
        path: '/abs/b.pdf',
        storedFilename: 'b-doc.pdf',
        sizeBytes: 8,
        originalFilename: 'b.pdf',
        mimeType: 'application/pdf',
      })
    const onSendMessage = vi.fn()
    render(<ChatInputArea taskId="task-1" onSendMessage={onSendMessage} />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('a.png')] } })
    fireEvent.change(input, { target: { files: [_makeFile('b.pdf')] } })
    await waitFor(() => {
      const chips = screen.getAllByTestId('chat-input-chip')
      expect(chips).toHaveLength(2)
      expect(chips[0].dataset.chipState).toBe('ready')
      expect(chips[1].dataset.chipState).toBe('ready')
    })
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'check these' } })
    await act(async () => {
      fireEvent.click(screen.getByTestId('chat-input-send'))
    })
    expect(onSendMessage).toHaveBeenCalledExactlyOnceWith('check these', [
      '/abs/a.png',
      '/abs/b.pdf',
    ])
    // Ready chips dropped after send.
    await waitFor(() =>
      expect(screen.queryAllByTestId('chat-input-chip')).toHaveLength(0),
    )
  })

  it('error chips persist after send so the user sees what failed', async () => {
    uploadMock.mockRejectedValueOnce(new Error('boom'))
    const onSendMessage = vi.fn()
    render(<ChatInputArea taskId="task-1" onSendMessage={onSendMessage} />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('bad.png')] } })
    await waitFor(() => {
      const chip = screen.getByTestId('chat-input-chip')
      expect(chip.dataset.chipState).toBe('error')
    })
    const ta = screen.getByTestId('chat-input-textarea')
    fireEvent.change(ta, { target: { value: 'hi' } })
    await act(async () => {
      fireEvent.click(screen.getByTestId('chat-input-send'))
    })
    // Error chip kept.
    const chip = screen.getByTestId('chat-input-chip')
    expect(chip.dataset.chipState).toBe('error')
    // Send received only the text + no paths.
    expect(onSendMessage).toHaveBeenCalledExactlyOnceWith('hi', [])
  })
})


describe('ChatInputArea — chip remove + status badge', () => {
  it('clicking the chip × removes the chip', async () => {
    uploadMock.mockResolvedValueOnce({
      path: '/p',
      storedFilename: 'x.png',
      sizeBytes: 4,
      originalFilename: 'x.png',
      mimeType: '',
    })
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('x.png')] } })
    await waitFor(() => {
      expect(screen.getByTestId('chat-input-chip')).toBeInTheDocument()
    })
    fireEvent.click(screen.getByTestId('chat-input-chip-remove'))
    expect(
      screen.queryByTestId('chat-input-chip'),
    ).not.toBeInTheDocument()
  })

  it('header status cycles uploading → attached → ready', async () => {
    uploadMock.mockImplementationOnce(
      () =>
        new Promise((resolve) =>
          setTimeout(
            () =>
              resolve({
                path: '/p',
                storedFilename: 'x.png',
                sizeBytes: 4,
                originalFilename: 'x.png',
                mimeType: '',
              }),
            5,
          ),
        ),
    )
    render(<ChatInputArea taskId="task-1" />)
    expect(screen.getByTestId('chat-input-status').textContent).toMatch(
      /^ready$/i,
    )
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('x.png')] } })
    expect(screen.getByTestId('chat-input-status').textContent).toMatch(
      /^uploading 1 file$/i,
    )
    await waitFor(() => {
      expect(screen.getByTestId('chat-input-status').textContent).toMatch(
        /^1 file attached$/i,
      )
    })
    // Remove chip → back to ready.
    fireEvent.click(screen.getByTestId('chat-input-chip-remove'))
    expect(screen.getByTestId('chat-input-status').textContent).toMatch(
      /^ready$/i,
    )
  })

  it('header status flips to error when an upload fails', async () => {
    uploadMock.mockRejectedValueOnce(new Error('boom'))
    render(<ChatInputArea taskId="task-1" />)
    const input = screen.getByTestId(
      'chat-input-file-input',
    ) as HTMLInputElement
    fireEvent.change(input, { target: { files: [_makeFile('x.png')] } })
    await waitFor(() => {
      expect(screen.getByTestId('chat-input-status').textContent).toMatch(
        /^1 attachment failed$/i,
      )
    })
  })
})


describe('ChatInputArea — clipboard paste', () => {
  it('pasting a screenshot stages an uploading chip and uploads via the same hook as the picker', async () => {
    let resolveUpload: ((v: unknown) => void) | null = null
    uploadMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveUpload = resolve
        }),
    )
    render(<ChatInputArea taskId="task-1" />)
    const ta = screen.getByTestId('chat-input-textarea')
    const file = _makeFile('clip.png', 'data', 'image/png')

    _firePaste(ta, [{ type: 'image/png', file }])

    // Upload now runs after an async readability probe, so the chip appears a
    // tick later — await it rather than reading synchronously.
    const chip = await screen.findByTestId('chat-input-chip')
    expect(chip.dataset.chipState).toBe('uploading')
    expect(uploadMock).toHaveBeenCalledWith('task-1', file)

    resolveUpload!({
      path: '/var/lib/council-agent/dev/task-1/.attachments/abc-clip.png',
      storedFilename: 'abc-clip.png',
      sizeBytes: 4,
      originalFilename: 'clip.png',
      mimeType: 'image/png',
    })
    await waitFor(() => {
      expect(
        screen.getByTestId('chat-input-chip').dataset.chipState,
      ).toBe('ready')
    })
  })

  it('pasting plain text does not create a chip or call upload', () => {
    render(<ChatInputArea taskId="task-1" />)
    const ta = screen.getByTestId('chat-input-textarea')
    // Pure text clipboard — no image items; jsdom-style synthetic event
    // can't actually drop text into the textarea (no execCommand), but
    // we assert the handler is a no-op: no chip, no upload.
    _firePaste(ta, [{ type: 'text/plain', file: null }])

    expect(uploadMock).not.toHaveBeenCalled()
    expect(screen.queryByTestId('chat-input-chip')).not.toBeInTheDocument()
    expect(toast.info).not.toHaveBeenCalled()
  })

  it('pasting an image as a file:// link (Telegram on macOS) hints instead of no-op', () => {
    render(<ChatInputArea taskId="task-1" />)
    const ta = screen.getByTestId('chat-input-textarea')

    const handled = _firePasteFileUrl(ta, TELEGRAM_FILE_URL)

    // preventDefault → the raw path is not dropped into the textarea.
    expect(handled).toBe(false)
    expect(toast.info).toHaveBeenCalledWith(CLIPBOARD_IMAGE_HINT)
    // No upload and no chip — there is no readable file to stage.
    expect(uploadMock).not.toHaveBeenCalled()
    expect(screen.queryByTestId('chat-input-chip')).not.toBeInTheDocument()
  })

  it('pasting an unreadable image (Safari + Telegram sandbox) hints and does not upload', async () => {
    render(<ChatInputArea taskId="task-1" />)
    const ta = screen.getByTestId('chat-input-textarea')

    _firePaste(ta, [{ type: 'image/jpeg', file: _makeUnreadableImage() }])

    await waitFor(() =>
      expect(toast.info).toHaveBeenCalledWith(CLIPBOARD_IMAGE_HINT),
    )
    expect(uploadMock).not.toHaveBeenCalled()
    expect(screen.queryByTestId('chat-input-chip')).not.toBeInTheDocument()
  })

  it('pasting a non-image file:// link does not trigger the image hint', () => {
    render(<ChatInputArea taskId="task-1" />)
    const ta = screen.getByTestId('chat-input-textarea')

    _firePasteFileUrl(ta, 'file:///Users/wirbi/notes/todo.txt')

    expect(toast.info).not.toHaveBeenCalled()
  })

  it('paste with no taskId is a no-op (matches picker behavior)', () => {
    render(<ChatInputArea />)
    const ta = screen.getByTestId('chat-input-textarea')
    const file = _makeFile('clip.png', 'data', 'image/png')
    _firePaste(ta, [{ type: 'image/png', file }])
    // startUpload short-circuits without taskId, just like the paperclip path.
    expect(uploadMock).not.toHaveBeenCalled()
    expect(screen.queryByTestId('chat-input-chip')).not.toBeInTheDocument()
  })

  it('mixed clipboard (image + text) consumes only the image', async () => {
    uploadMock.mockResolvedValueOnce({
      path: '/abs/clip.png',
      storedFilename: 'clip.png',
      sizeBytes: 4,
      originalFilename: 'clip.png',
      mimeType: 'image/png',
    })
    render(<ChatInputArea taskId="task-1" />)
    const ta = screen.getByTestId('chat-input-textarea')
    const file = _makeFile('clip.png', 'data', 'image/png')

    _firePaste(ta, [
      { type: 'text/plain', file: null },
      { type: 'image/png', file },
    ])

    await waitFor(() => {
      expect(uploadMock).toHaveBeenCalledOnce()
    })
    expect(uploadMock).toHaveBeenCalledWith('task-1', file)
  })
})
