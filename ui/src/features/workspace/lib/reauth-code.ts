// --------------------------------------------------------------------------- #
// reauth-code — is this pasted thing a Claude sign-in code, or the link?      #
//                                                                             #
// Mirrors `_validate_reauth_code` in claude-bridge's `claude_code_runner.py`,  #
// deliberately: the runner stays the authority (it is the only party that can  #
// actually try the code), but the mistake this catches is made on ANOTHER page #
// and noticed here, so telling the person immediately is worth the duplication.#
//                                                                             #
// The mistake is not exotic. The card offers a link, the link opens a page,    #
// and the address of that page looks like the thing you were told to copy —   #
// so people copy it. Accepting it used to cost a minute of a doomed token      #
// exchange, then killed the card (2026-08-18, task 0b5ef2ec).                  #
// --------------------------------------------------------------------------- #


/** What the person is supposed to copy back, in their words not ours. */
export const REAUTH_CODE_HINT =
  'Open the sign-in link, approve, then copy the SHORT code the page shows '
  + 'afterwards (it looks like abc123#def456) — not the address of the page.'


export interface ReauthCodeCheck {
  /** The code to send, normalised. Empty when `error` is set. */
  code: string
  /** Why it cannot be a sign-in code — shown under the input. */
  error: string
}


/**
 * Normalise a pasted value into a sign-in code, or say what it is instead.
 *
 * Generous where generosity is safe: a pasted CALLBACK url really does carry
 * the code, so it is lifted out rather than refused. The AUTHORIZE url does
 * not — its `code=true` is a flag, not a code — and that is the one people
 * actually paste.
 */
export function checkReauthCode(raw: string): ReauthCodeCheck {
  const value = raw.trim().replace(/^["'`]+|["'`]+$/g, '').trim()
  if (!value) return { code: '', error: '' }

  if (/^https?:\/\//i.test(value)) {
    let params: URLSearchParams | null = null
    try {
      params = new URL(value).searchParams
    } catch {
      params = null
    }
    const codeParam = params?.getAll('code').find((c) => c && c !== 'true')
    if (!codeParam) {
      return {
        code: '',
        error: `That is the sign-in link, not the code. ${REAUTH_CODE_HINT}`,
      }
    }
    const state = params?.getAll('state').find(Boolean)
    return { code: state ? `${codeParam}#${state}` : codeParam, error: '' }
  }

  if (/\s/.test(value)) {
    return {
      code: '',
      error: `That does not look like a sign-in code. ${REAUTH_CODE_HINT}`,
    }
  }

  return { code: value, error: '' }
}
