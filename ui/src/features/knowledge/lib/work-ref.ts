/**
 * Can this provenance reference be rendered as a link? (AF-122)
 *
 * TypeScript mirror of `is_followable_ref` in
 * `packages/shared/src/ai_council_shared/work_extractor.py`. Only an absolute
 * http(s) URL can be followed: the fallback form a forge without web URLs
 * produces (`mr:42`) becomes a relative href into Council's own origin, which
 * lands the reader somewhere unrelated — worse than plain text, because it
 * looks navigable.
 */
export function isFollowableRef(workRef: string): boolean {
  return workRef.startsWith('http://') || workRef.startsWith('https://')
}
