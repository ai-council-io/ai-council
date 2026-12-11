import { describe, it, expect } from 'vitest'
import { rowsToMessages, type ConversationMessageRow } from './use-conversation-messages'

function row(over: Partial<ConversationMessageRow>): ConversationMessageRow {
  return {
    id: 1,
    conversation_id: 'c1',
    user_id: 'u1',
    project_id: 'p1',
    prompt_request_id: 'prid-1',
    role: 'assistant',
    kind: 'assistant_text',
    content: '',
    payload: null,
    attachments: null,
    seq: 1,
    turn_seq: 1,
    created_at: 0,
    ...over,
  } as ConversationMessageRow
}

describe('rowsToMessages — agent artifacts', () => {
  it('folds {kind:"artifact"} attachments onto the assistant bubble', () => {
    const rows = [
      row({ seq: 1, turn_seq: 1, kind: 'assistant_text', content: 'Saved it.' }),
      row({
        seq: 2,
        turn_seq: 2,
        kind: 'assistant_text',
        content: '',
        attachments: [
          {
            kind: 'artifact',
            artifact_id: 'art-1',
            filename: 'analysis.md',
            mime_type: 'text/markdown',
            size: 1234,
          },
        ],
      }),
    ]
    const msgs = rowsToMessages(rows)
    expect(msgs).toHaveLength(1)
    expect(msgs[0].content).toBe('Saved it.')
    expect(msgs[0].artifacts).toEqual([
      { artifactId: 'art-1', filename: 'analysis.md', mimeType: 'text/markdown', size: 1234 },
    ])
  })

  it('keeps a bubble that has artifacts but no text', () => {
    const rows = [
      row({
        kind: 'assistant_text',
        content: '',
        attachments: [{ kind: 'artifact', artifact_id: 'a', filename: 'x.md' }],
      }),
    ]
    const msgs = rowsToMessages(rows)
    expect(msgs).toHaveLength(1)
    expect(msgs[0].artifacts?.[0].artifactId).toBe('a')
  })

  it('ignores non-artifact attachments on assistant rows', () => {
    const rows = [
      row({
        kind: 'assistant_text',
        content: 'hi',
        attachments: [{ name: 'upload.png', mime_type: 'image/png', size: 10 }],
      }),
    ]
    const msgs = rowsToMessages(rows)
    expect(msgs[0].artifacts).toBeUndefined()
  })
})
