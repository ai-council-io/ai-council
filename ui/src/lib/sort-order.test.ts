import { describe, expect, it } from 'vitest'
import { byCodeUnit } from './sort-order'

/**
 * The inputs below are chosen so a locale-aware comparator ANSWERS DIFFERENTLY.
 * On `['a.txt', 'B.txt']` the two agree, so that input proves nothing — which is
 * how three call sites carried a "deliberately not localeCompare" comment with
 * nothing checking it.
 */
describe('byCodeUnit', () => {
  it('orders uppercase before lowercase, unlike localeCompare', () => {
    const input = ['a.txt', 'B.txt', '_a.txt']

    expect([...input].sort(byCodeUnit)).toEqual(['B.txt', '_a.txt', 'a.txt'])

    // The control: en-US disagrees on this very input. If this ever starts
    // matching, the input has stopped discriminating and the test above is
    // no longer evidence of anything.
    expect([...input].sort((x, y) => x.localeCompare(y, 'en-US')))
      .not.toEqual(['B.txt', '_a.txt', 'a.txt'])
  })

  it('agrees with a bare sort(), which is the behaviour it makes explicit', () => {
    const input = ['zebra', 'Zebra', 'apple', 'Apple', '_x', 'é', 'e']
    expect([...input].sort(byCodeUnit)).toEqual([...input].sort())
  })

  it('does not depend on the process locale', () => {
    const input = ['ä.txt', 'z.txt', 'a.txt']
    // Code units put 'ä' (U+00E4) after 'z' (U+007A); a German locale does not.
    expect([...input].sort(byCodeUnit)).toEqual(['a.txt', 'z.txt', 'ä.txt'])
    expect([...input].sort((x, y) => x.localeCompare(y, 'de-DE')))
      .toEqual(['a.txt', 'ä.txt', 'z.txt'])
  })

  it('is a total order: equal strings compare equal', () => {
    expect(byCodeUnit('same', 'same')).toBe(0)
  })
})
