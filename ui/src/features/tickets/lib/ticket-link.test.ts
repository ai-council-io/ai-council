import { describe, expect, it } from 'vitest'
import { ticketHref, ticketRef } from './ticket-link'

// A ticket is named the way its tracker names it: Redmine and GitHub by a number, which people
// write "#123"; Jira by a key, which carries its project and is written bare — "#KC-12" is a
// spelling no Jira page uses.
describe('ticketRef', () => {
  it.each([
    ['53368', '#53368'],
    ['KC-12', 'KC-12'],
    ['OPS_2-7', 'OPS_2-7'],
  ])('%s is written %s', (externalId, written) => {
    expect(ticketRef(externalId)).toBe(written)
  })
})

describe('ticketHref', () => {
  it('a key is a path segment as it stands', () => {
    expect(ticketHref('p1', 'KC-12')).toBe('/projects/p1/tickets/KC-12')
  })
})
