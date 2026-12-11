// --------------------------------------------------------------------------- #
// branch-name — normalize an LLM-drafted branch name into a valid git ref.    #
//                                                                             #
// Backs the New Task dialog's «suggest» button: the host-side agent drafts a  #
// branch name from the task title (already single-lined + fence-stripped by   #
// the worker's extractor); this is the second line of defense that guarantees #
// whatever lands in the input passes the `branchReady` gate (non-empty, no    #
// whitespace) and git's ref rules. Pure + side-effect free.                   #
// --------------------------------------------------------------------------- #


/**
 * Practical cap for a drafted name. Git allows longer refs, but a branch
 * name nobody can read defeats the point; the slice happens before the
 * trailing-separator trim so the cap never leaves a dangling `-` or `/`.
 */
const MAX_BRANCH_LENGTH = 60


/**
 * Normalize a raw model answer into a valid git branch name.
 *
 * Steps: drop one wrapping code fence → keep the first line only → lowercase
 * → map every git-unfriendly character to a hyphen → collapse separator runs
 * and `..` sequences → strip a trailing `.lock` (git treats such refs as
 * locked) → cap the length → trim leading/trailing separators and dots.
 * Pure garbage collapses to `''`; the dialog then keeps the input untouched
 * and shows the «draft unusable — type the branch name manually» banner
 * instead of celebrating a success over an empty field.
 */
export function sanitizeBranchName(raw: string): string {
  let text = raw.trim()

  // One wrapping code fence may survive the trip — strip it BEFORE picking
  // the first line, otherwise the fence header becomes the whole answer.
  // Handles both the multi-line shape (```lang\n…\n```) and the inline one
  // (```…```).
  if (text.startsWith('```') && text.endsWith('```') && text.length > 6) {
    text = text.slice(3, -3)
    const firstNewline = text.indexOf('\n')
    if (firstNewline !== -1 && /^[a-z]*$/i.test(text.slice(0, firstNewline).trim())) {
      text = text.slice(firstNewline + 1)
    }
  }

  // A branch name is single-line — drop any rationale the model appended.
  let name = (text.split('\n')[0] ?? '').trim()

  // A stray unclosed fence header (```lang …) still clings to the line.
  if (name.startsWith('```')) {
    name = name.replace(/^```[a-z]*[ \t]*/i, '').trim()
  }

  name = name.toLowerCase()
  // Anything outside the safe set (spaces, `_`, `~^:?*[]\`, unicode, …)
  // becomes a hyphen.
  name = name.replace(/[^a-z0-9/.-]+/g, '-')
  // `..` is invalid anywhere in a git ref; a lone `.` between words is fine.
  name = name.replace(/\.{2,}/g, '.')
  // Collapse separator runs produced by adjacent replacements.
  name = name.replace(/-{2,}/g, '-').replace(/\/{2,}/g, '/')
  // A trailing ".lock" makes git refuse the ref as already locked.
  name = name.replace(/\.lock$/, '')
  name = name.slice(0, MAX_BRANCH_LENGTH)
  // The slice may land mid-word on a separator; trim both ends clean.
  name = name.replace(/[/\-.]+$/, '').replace(/^[/\-.]+/, '')
  return name
}
