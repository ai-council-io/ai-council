/**
 * What a project's review queue holds and what today's budget went on, by kind (KR-23, KR-27): the
 * sentences the settings line and panel 07 both say, so two screens cannot describe one queue in two
 * ways. They carry the counts as graph-service sent them and decide nothing — whether a screen has the
 * counts to split by is the screen's own question.
 */

const FIGURE = new Intl.NumberFormat('en-US')

/** What each kind asks, for a reader who meets the words here. */
export const KINDS_EXPLAINED =
  'A code task asks whether an entry still holds against its code; a pair asks whether two entries say the same thing.'

function Count({ n, one, many }: Readonly<{ n: number; one: string; many: string }>) {
  return (
    <>
      <span className="tabular-nums text-foreground">{FIGURE.format(n)}</span> {n === 1 ? one : many}
    </>
  )
}

/** "N entries wait for review: C code tasks, P pairs, and S measurement probes." */
export function WaitingByKind({
  waiting,
  code,
  pairs,
  probes,
}: Readonly<{ waiting: number; code: number; pairs: number; probes: number }>) {
  return (
    <>
      <Count n={waiting} one="entry" many="entries" /> {waiting === 1 ? 'waits' : 'wait'} for review:{' '}
      <Count n={code} one="code task" many="code tasks" />, <Count n={pairs} one="pair" many="pairs" />, and{' '}
      <Count n={probes} one="measurement probe" many="measurement probes" />.
    </>
  )
}

/**
 * "Of today's budget, K went to the reviewer: c code tasks, p pairs and s measurement probes" — without
 * its full stop, because each screen says what follows it. A review a person asked for is outside the
 * budget and not among these.
 */
export function TodayByKind({ code, pairs, probes }: Readonly<{ code: number; pairs: number; probes: number }>) {
  return (
    <>
      Of today&apos;s budget, <span className="tabular-nums text-foreground">{FIGURE.format(code + pairs + probes)}</span>{' '}
      went to the reviewer: <Count n={code} one="code task" many="code tasks" />,{' '}
      <Count n={pairs} one="pair" many="pairs" /> and{' '}
      <Count n={probes} one="measurement probe" many="measurement probes" />
    </>
  )
}
