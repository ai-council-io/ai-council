import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { rulesUnread } from '../lib/push-rules'
import { PushRulesUnreadNote } from './PushRulesUnreadNote'

// The forge's own sentence, as forge-service writes it for Bitbucket without repository admin.
const BLIND =
  "Bitbucket did not show this connection the branch's restrictions (HTTP 403; reading them takes " +
  'repository admin) — Bitbucket enforces them when the push arrives'

const pushed = { pushed_sha: 'a'.repeat(40), remote_ref: 'refs/heads/main' }

describe('rulesUnread', () => {
  it('names nothing when every branch rule was read', () => {
    expect(rulesUnread(undefined)).toEqual([])
    expect(rulesUnread({ ...pushed, protection_unreadable_because: '' })).toEqual([])
    expect(rulesUnread(pushed)).toEqual([])
  })

  it('carries the forge sentence of a single-repository push', () => {
    expect(rulesUnread({ ...pushed, protection_unreadable_because: BLIND })).toEqual([
      { repo: '', because: BLIND },
    ])
  })

  it('names each repository of a multi-repository push whose rules were not shown', () => {
    const result = {
      ...pushed,
      protection_unreadable_because: BLIND,
      repos: [
        { repo: 'api', ...pushed, protection_unreadable_because: BLIND },
        { repo: 'web', ...pushed, protection_unreadable_because: '' },
      ],
    }

    expect(rulesUnread(result)).toEqual([{ repo: 'api', because: BLIND }])
  })
})

describe('PushRulesUnreadNote', () => {
  it('renders nothing when the rules were read', () => {
    const { container } = render(<PushRulesUnreadNote result={pushed} />)

    expect(container).toBeEmptyDOMElement()
  })

  it('says Council did not check the rules, in the forge words', () => {
    render(<PushRulesUnreadNote result={{ ...pushed, protection_unreadable_because: BLIND }} />)

    const note = screen.getByTestId('push-rules-unread')
    expect(note).toHaveAttribute('role', 'status')
    expect(note).toHaveTextContent("Council did not check this branch's rules")
    expect(note).toHaveTextContent(`${BLIND}.`)
  })

  it('prefixes each sentence with its repository on a multi-repository push', () => {
    const result = {
      ...pushed,
      repos: [{ repo: 'api', ...pushed, protection_unreadable_because: BLIND }],
    }

    render(<PushRulesUnreadNote result={result} />)

    expect(screen.getByTestId('push-rules-unread')).toHaveTextContent(`api: ${BLIND}.`)
  })
})
