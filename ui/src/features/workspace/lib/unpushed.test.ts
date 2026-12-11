import { describe, it, expect } from 'vitest'

import { describeUnpushed } from './unpushed'

// --------------------------------------------------------------------------- #
// The four bases, the confirmed zero, and the unknown — with a POSITIVE        #
// CONTROL in the set: a synchronised branch must read as "nothing to push",    #
// otherwise the suite cannot tell "the rules are wrong" from "the helper is    #
// broken and hides everything".                                               #
// --------------------------------------------------------------------------- #


describe('describeUnpushed — the count is only ever shown with its basis', () => {
  it('a CONFIRMED zero hides the line and withholds the push station', () => {
    // The positive control. If this ever reports "unavailable" the helper is
    // broken, and every other assertion below would be meaningless.
    const r = describeUnpushed(0, 'upstream', 'main')
    expect(r.visible).toBe(false)
    expect(r.offerPush).toBe(false)
    expect(r.unknown).toBe(false)
  })

  it('an UNMEASURABLE count renders as absence and still offers the push', () => {
    // The regression: `-1` used to hide the push station, which on a branch
    // made by `checkout -b` (no upstream, and `git push` without `-u` never
    // adds one) meant Push was unreachable for the life of the task.
    for (const [count, basis] of [
      [-1, undefined],
      [-1, 'unknown'],
      [3, 'unknown'],
      [undefined, undefined],
    ] as const) {
      const r = describeUnpushed(count, basis, 'main')
      expect(r.unknown, `count=${count} basis=${basis}`).toBe(true)
      expect(r.visible).toBe(true)
      expect(r.offerPush).toBe(true)
      expect(r.label).toContain('unavailable')
      // Never a number where none was measured.
      expect(r.label).not.toMatch(/\b0\b/)
    }
  })

  it('names the reference when there IS one', () => {
    for (const basis of ['upstream', 'remote_ref'] as const) {
      const r = describeUnpushed(3, basis, 'feat/x')
      expect(r.label).toContain('3 commits ahead of the remote')
      expect(r.label).toContain('feat/x')
      expect(r.offerPush).toBe(true)
    }
  })

  it('says the branch is absent rather than pretending it is behind', () => {
    const r = describeUnpushed(2, 'branch_absent', 'feat/x')
    expect(r.label).toContain('branch not on the remote yet')
    expect(r.label).toContain('2 commits')
    expect(r.label).not.toContain('ahead of')
  })

  it('a multi-repo stand whose repos disagree says so', () => {
    const r = describeUnpushed(5, 'mixed', 'main')
    expect(r.label).toContain('different references')
    expect(r.offerPush).toBe(true)
  })

  it('an older gateway sends a count with no basis — the count is stated, the reference is not', () => {
    const r = describeUnpushed(4, undefined, 'main')
    expect(r.label).toBe('4 commits unpushed')
    expect(r.label).not.toContain('remote')
    expect(r.offerPush).toBe(true)
  })

  it('the bases fall into a PINNED partition — not merely N distinct strings', () => {
    // The key is the classification, not the pair (basis, count): `unknown` is
    // the only basis with a negative count, so including the count would let a
    // mis-classified basis hide behind a correct number.
    //
    // Counting distinct labels was the first shape of this check and it was too
    // weak. `size === 4` over five bases is green in the intended world
    // (upstream == remote_ref, the other three distinct) AND in an unintended
    // one (branch_absent == unknown, while upstream and remote_ref drift
    // apart). Cardinality is a CONSEQUENCE of the partition, not the partition.
    // Assert WHICH pair may collapse, so the collapse is a pinned fact rather
    // than the unstated reason behind a number — and so losing it goes red too.
    const label = (b: Parameters<typeof describeUnpushed>[1]) =>
      describeUnpushed(b === 'unknown' ? -1 : 2, b, 'main').label

    // The one deliberate collapse: we do not know the remote's NAME in either
    // case (the agent computes it but does not put it on the wire), so claiming
    // a difference here would be invented.
    expect(label('upstream')).toBe(label('remote_ref'))

    // Every other basis differs from that pair and from each other.
    const distinct = ['upstream', 'branch_absent', 'mixed', 'unknown'] as const
    for (let i = 0; i < distinct.length; i++) {
      for (let j = i + 1; j < distinct.length; j++) {
        expect(
          label(distinct[i]!),
          `${distinct[i]} vs ${distinct[j]}`,
        ).not.toBe(label(distinct[j]!))
      }
    }
  })

  it('singular and plural are not the same string', () => {
    expect(describeUnpushed(1, 'upstream', 'main').label).toContain('1 commit ')
    expect(describeUnpushed(2, 'upstream', 'main').label).toContain('2 commits ')
  })
})
