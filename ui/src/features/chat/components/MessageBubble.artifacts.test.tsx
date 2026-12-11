import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

vi.mock('@/components/common/Markdown', () => ({
  Markdown: ({ content }: { content: string }) => <div>{content}</div>,
}))

const downloadArtifact = vi.fn()
const fetchArtifactBlobUrl = vi.fn()
vi.mock('../api/download-artifact', () => ({
  downloadArtifact: (...args: unknown[]) => downloadArtifact(...args),
  fetchArtifactBlobUrl: (...args: unknown[]) => fetchArtifactBlobUrl(...args),
}))

// jsdom has no real object-URL plumbing; the image component revokes on unmount.
if (typeof URL.revokeObjectURL !== 'function') {
  URL.revokeObjectURL = vi.fn()
}

import { MessageBubble } from './MessageBubble'
import type { ChatMessage } from '../types'

const MSG: ChatMessage = {
  role: 'assistant',
  content: 'I saved the analysis.',
  artifacts: [
    { artifactId: 'art-1', filename: 'analysis.md', mimeType: 'text/markdown', size: 2048 },
  ],
}

const IMG_MSG: ChatMessage = {
  role: 'assistant',
  content: 'Here is the screenshot.',
  artifacts: [
    { artifactId: 'img-1', filename: 'tool-image-tool_x-0.png', mimeType: 'image/png', size: 1234 },
  ],
}

describe('MessageBubble — artifact downloads', () => {
  beforeEach(() => downloadArtifact.mockReset())

  // image-artifact behaviour shares this describe's reset above

  it('renders a download chip with filename and size', () => {
    render(<MessageBubble message={MSG} conversationId="conv-1" />)
    expect(screen.getByText('analysis.md')).toBeInTheDocument()
    expect(screen.getByText('2.0 KB')).toBeInTheDocument()
  })

  it('downloads the artifact on click', async () => {
    downloadArtifact.mockResolvedValueOnce(undefined)
    render(<MessageBubble message={MSG} conversationId="conv-1" />)
    fireEvent.click(screen.getByRole('button', { name: /analysis\.md/i }))
    await waitFor(() =>
      expect(downloadArtifact).toHaveBeenCalledWith('conv-1', 'art-1', 'analysis.md'),
    )
  })

  it('shows an error when the download fails', async () => {
    downloadArtifact.mockRejectedValueOnce(new Error('boom'))
    render(<MessageBubble message={MSG} conversationId="conv-1" />)
    fireEvent.click(screen.getByRole('button', { name: /analysis\.md/i }))
    await waitFor(() =>
      expect(screen.getByText(/download failed/i)).toBeInTheDocument(),
    )
  })

  it('does not render chips without a conversationId (e.g. shared view)', () => {
    render(<MessageBubble message={MSG} />)
    expect(screen.queryByText('analysis.md')).not.toBeInTheDocument()
  })
})

describe('MessageBubble — image artifacts', () => {
  beforeEach(() => {
    downloadArtifact.mockReset()
    fetchArtifactBlobUrl.mockReset()
  })

  it('renders an image artifact inline (not as a download chip)', async () => {
    fetchArtifactBlobUrl.mockResolvedValue('blob:fake-url')
    render(<MessageBubble message={IMG_MSG} conversationId="conv-1" />)
    const img = await screen.findByRole('img', { name: 'tool-image-tool_x-0.png' })
    expect(img).toHaveAttribute('src', 'blob:fake-url')
    expect(fetchArtifactBlobUrl).toHaveBeenCalledWith('conv-1', 'img-1')
  })

  it('saves the image on click', async () => {
    fetchArtifactBlobUrl.mockResolvedValue('blob:fake-url')
    downloadArtifact.mockResolvedValueOnce(undefined)
    render(<MessageBubble message={IMG_MSG} conversationId="conv-1" />)
    fireEvent.click(await screen.findByRole('button', { name: /download tool-image/i }))
    await waitFor(() =>
      expect(downloadArtifact).toHaveBeenCalledWith('conv-1', 'img-1', 'tool-image-tool_x-0.png'),
    )
  })

  it('falls back to a download chip when the image bytes fail to load', async () => {
    fetchArtifactBlobUrl.mockRejectedValue(new Error('boom'))
    render(<MessageBubble message={IMG_MSG} conversationId="conv-1" />)
    // No <img>; the file chip (filename text) stands in instead.
    await waitFor(() => expect(screen.getByText('tool-image-tool_x-0.png')).toBeInTheDocument())
    expect(screen.queryByRole('img')).not.toBeInTheDocument()
  })
})
