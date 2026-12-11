import { describe, expect, it } from 'vitest'

import { checkReauthCode } from './reauth-code'


describe('what is a sign-in code, and what is merely in the clipboard', () => {
  it('takes a plain code, quotes and all', () => {
    expect(checkReauthCode('abc123#x')).toEqual({ code: 'abc123#x', error: '' })
    expect(checkReauthCode('  "abc123#x" ').code).toBe('abc123#x')
  })

  it('refuses the sign-in link and says what to copy instead', () => {
    // The card offers this link, so this link is what people paste. The runner
    // used to accept it, spend a minute failing the exchange with it, and end
    // the flow (2026-08-18, task 0b5ef2ec).
    const result = checkReauthCode(
      'https://claude.com/cai/oauth/authorize?code=true&client_id=abc&state=x',
    )
    expect(result.code).toBe('')
    expect(result.error).toMatch(/not the code/i)
    expect(result.error).toMatch(/abc123#def456/)
  })

  it('lifts the code out of a pasted callback url', () => {
    expect(
      checkReauthCode('https://claude.com/oauth/callback?code=REAL&state=x').code,
    ).toBe('REAL#x')
  })

  it('refuses prose', () => {
    expect(checkReauthCode('here is the code abc123').error).toMatch(/does not look/i)
  })

  it('says nothing about an empty box — the button is simply disabled', () => {
    expect(checkReauthCode('   ')).toEqual({ code: '', error: '' })
  })
})
