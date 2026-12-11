import type { GlobPreview } from '../api/use-conventions'

/**
 * The toast a save answers with, said the way the rule's scope delivers it.
 *
 * A path rule says what its globs name in the analysed project today (ADR-148) — the path rule's
 * `bound_count`. Zero is not an error there: a path rule exists to reach files that do not exist
 * yet, so the sentence says which zero it is instead of warning. An update carries the preview
 * only when it touched the binding, so a wording fix is answered plainly. A project-wide rule
 * binds to NO entity by design, so "Bound to 0 entities" would read as a dead rule — the MCP
 * answer stopped saying it for the same reason (knowledge/decision/17e0fb98dd334a34a41f61f9a26ad281).
 */
export function savedMessage(
  action: 'created' | 'updated',
  scope: string,
  boundCount: number,
  preview?: GlobPreview | null,
): string {
  const head = `Convention ${action}.`
  if (scope === 'path' && preview && preview.files_known > 0) {
    if (preview.matched === 0) {
      return (
        `${head} None of the ${preview.files_known} analysed files matches its globs — usually ` +
        'a spelling (globs are read from the repository root); expected only for files not created yet.'
      )
    }
    const dead = preview.unmatched_globs ?? []
    const tail = dead.length > 0 ? ` ${dead.join(', ')} matches no analysed file.` : ''
    return `${head} Its globs match ${preview.matched} of ${preview.files_known} analysed files today.${tail}`
  }
  if (action === 'updated') return head
  if (scope === 'project') return `${head} It applies to every file in the project.`
  if (scope === 'path') return `${head} It applies to the paths its globs match.`
  return `${head} Bound to ${boundCount} entities.`
}

/** The create toast — kept as its own name because the page reads it that way. */
export function createdMessage(
  scope: string,
  boundCount: number,
  preview?: GlobPreview | null,
): string {
  return savedMessage('created', scope, boundCount, preview)
}
