/**
 * When a review happened, in the granularity that changes the reader's mind.
 *
 * Deliberately NOT the branches screen's `sinceLabel`, which answers a different
 * question at a different granularity: how old a branch's tip is, in a
 * ten-character column, where everything under a day is "today". Here the
 * difference between a review from twenty minutes ago and one from this morning
 * is the difference between "this describes the code in front of me" and "this
 * describes what the code was".
 *
 * An unparseable or absent stamp yields `''` and the caller says nothing —
 * printing "just now" about a run whose time nobody recorded would invent it.
 */
export function reviewedAgo(iso: string, now: number = Date.now()): string {
  if (!iso) return ''
  const then = Date.parse(iso)
  if (Number.isNaN(then)) return ''
  const minutes = Math.floor((now - then) / 60_000)
  if (minutes < 1) return 'moments ago'
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? '' : 's'} ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} hour${hours === 1 ? '' : 's'} ago`
  const days = Math.floor(hours / 24)
  if (days < 31) return `${days} day${days === 1 ? '' : 's'} ago`
  const months = Math.floor(days / 30)
  if (months < 12) return `${months} month${months === 1 ? '' : 's'} ago`
  const years = Math.floor(days / 365)
  return `${years} year${years === 1 ? '' : 's'} ago`
}
