/**
 * Does what a person typed into the repository search NAME a repository — a link, an SSH
 * address, or owner/repo — rather than being words to filter by?
 *
 * Only a hint for OFFERING the "use by link" row: what the address actually names is decided
 * by the forge-service parser (`ai_council_shared.repo_link`), which refuses what is not one.
 */
export function looksLikeRepoAddress(text: string): boolean {
  const trimmed = text.trim()
  if (!trimmed || /\s/.test(trimmed)) return false
  return trimmed.includes('/')
}
