/** What a knowledge write answered about the entry's links (graph-service receipt). */
export interface KnowledgeWriteReceipt {
  fqn: string
  /** The entities the entry is linked to after the write. */
  linked_count?: number
  /**
   * Why the entry's links could not be written; empty when they were (ADR-193). The links are
   * replaced in one statement, so a failed one changed nothing: `linked_count` then counts the
   * links the entry already had, not an answer to the patterns just saved.
   */
  link_error?: string
}

export interface WriteToast {
  kind: 'success' | 'warning'
  message: string
}

/** What a person is told after creating an entry. A failed link is said, not shown as a count. */
export function createdToast(receipt: KnowledgeWriteReceipt): WriteToast {
  const linked = receipt.linked_count ?? 0
  if (receipt.link_error) {
    return {
      kind: 'warning',
      message:
        `Knowledge entry created, but linking it to code failed (${receipt.link_error}). ` +
        `It is linked to ${linked} entities for now; the next analysis links it by its patterns, ` +
        'or save it again to retry now.',
    }
  }
  return { kind: 'success', message: `Knowledge entry created. Linked to ${linked} entities.` }
}
