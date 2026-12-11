import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, within } from '@testing-library/react'
import { PushPolicyModal } from './PushPolicyModal'
import type { PushPolicyViolationDetail } from '@/types/api'

// PushPolicyModal — workspace push policy gate (T8.3.5.b.2).
//
// Two render paths:
//   * `policy_blocked`         — STATUS: NO-GO, transmit button locked
//   * `confirmations_missing`  — STATUS: HOLD, checklist + transmit
//
// Tests pin the deterministic vocabulary (no-go / hold / transmitting
// / transmit · push), the data-testid markers, and the
// instanceof-driven render decisions in CommitBottomBar.


function makeDetail(
  overrides: Partial<PushPolicyViolationDetail> = {},
): PushPolicyViolationDetail {
  return {
    type: 'confirmations_missing',
    reasons: ['protected_branch'],
    message: 'push requires confirmations: reasons=protected_branch',
    ...overrides,
  }
}


// `Dialog.Content` renders into a Radix Portal; a typical render
// container helper would miss it.  We query off `document.body`
// instead — Radix's portal lands there.
function inPortal() {
  return within(document.body)
}


describe('PushPolicyModal — render guard', () => {
  it('renders nothing when detail is null', () => {
    const { container } = render(
      <PushPolicyModal
        detail={null}
        isPending={false}
        onClose={vi.fn()}
        onRetry={vi.fn()}
      />,
    )
    expect(container).toBeEmptyDOMElement()
    // No portal content either.
    expect(
      document.body.querySelector('[data-testid="push-policy-modal"]'),
    ).toBeNull()
  })
})


describe('PushPolicyModal — confirmations_missing path', () => {
  let onClose: ReturnType<typeof vi.fn<() => void>>
  let onRetry: ReturnType<typeof vi.fn<(confirmedReasons: string[]) => void>>

  beforeEach(() => {
    onClose = vi.fn()
    onRetry = vi.fn()
  })
  it('renders the HOLD status banner with the operator-console wording', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const banner = inPortal().getByTestId('push-policy-modal-status-banner')
    expect(banner).toHaveTextContent(/needs your confirmation/i)
    expect(banner).toHaveTextContent(/2 confirmations required/i)
  })

  it('singularises the confirmation count for one reason', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({ reasons: ['protected_branch'] })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const banner = inPortal().getByTestId('push-policy-modal-status-banner')
    expect(banner).toHaveTextContent(/1 confirmation required/i)
  })

  it('renders one numbered checklist row per reason in order', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals', 'required_status_checks'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const reasons = inPortal()
      .getAllByTestId(/^push-policy-reason-/)
      // Filter to the row-level testids (drop toggle-children).
      .filter((el) => el.tagName.toLowerCase() === 'li')

    expect(reasons).toHaveLength(3)
    expect(reasons[0].getAttribute('data-code')).toBe('protected_branch')
    expect(reasons[1].getAttribute('data-code')).toBe('requires_approvals')
    expect(reasons[2].getAttribute('data-code')).toBe('required_status_checks')
    // Reasons are not a sequence, so they carry no numbers.
    expect(reasons[0]).not.toHaveTextContent(/01/)
  })

  it('starts every checkbox unticked', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    for (const code of ['protected_branch', 'requires_approvals']) {
      const toggle = inPortal().getByTestId(`push-policy-reason-toggle-${code}`)
      expect(toggle).toHaveAttribute('data-state', 'unchecked')
      expect(toggle).toHaveAttribute('aria-pressed', 'false')
    }
  })

  it('ticks a checkbox on click and unticks it on the second click', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({ reasons: ['protected_branch'] })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const toggle = inPortal().getByTestId(
      'push-policy-reason-toggle-protected_branch',
    )
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('data-state', 'checked')
    expect(toggle).toHaveAttribute('aria-pressed', 'true')

    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('data-state', 'unchecked')
    expect(toggle).toHaveAttribute('aria-pressed', 'false')
  })

  it('disables transmit until every reason is ticked', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const transmit = inPortal().getByTestId('push-policy-modal-transmit')
    expect(transmit).toBeDisabled()
    expect(transmit).toHaveTextContent(/^push$/i)

    // Tick one — still disabled.
    fireEvent.click(
      inPortal().getByTestId('push-policy-reason-toggle-protected_branch'),
    )
    expect(transmit).toBeDisabled()

    // Tick the second — now enabled.
    fireEvent.click(
      inPortal().getByTestId('push-policy-reason-toggle-requires_approvals'),
    )
    expect(transmit).toBeEnabled()
  })

  it('fires onRetry with the confirmed reason codes when transmit is clicked', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    fireEvent.click(
      inPortal().getByTestId('push-policy-reason-toggle-protected_branch'),
    )
    fireEvent.click(
      inPortal().getByTestId('push-policy-reason-toggle-requires_approvals'),
    )
    fireEvent.click(inPortal().getByTestId('push-policy-modal-transmit'))

    expect(onRetry).toHaveBeenCalledTimes(1)
    const codes = onRetry.mock.calls[0][0] as string[]
    expect(new Set(codes)).toEqual(
      new Set(['protected_branch', 'requires_approvals']),
    )
  })

  it('updates the progress label as boxes are ticked', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const progress = inPortal().getByTestId('push-policy-modal-progress')
    expect(progress).toHaveTextContent(/0 of 2 acknowledged/i)

    fireEvent.click(
      inPortal().getByTestId('push-policy-reason-toggle-protected_branch'),
    )
    expect(progress).toHaveTextContent(/1 of 2 acknowledged/i)
  })

  it('shows transmitting label while isPending=true', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({ reasons: ['protected_branch'] })}
        isPending={true}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const transmit = inPortal().getByTestId('push-policy-modal-transmit')
    expect(transmit).toHaveTextContent(/pushing/i)
    expect(transmit).toBeDisabled()
  })

  it('fires onClose when the cancel button is clicked', () => {
    render(
      <PushPolicyModal
        detail={makeDetail()}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    fireEvent.click(inPortal().getByTestId('push-policy-modal-cancel'))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})


describe('PushPolicyModal — policy_blocked path', () => {
  let onClose: ReturnType<typeof vi.fn<() => void>>
  let onRetry: ReturnType<typeof vi.fn<(confirmedReasons: string[]) => void>>

  beforeEach(() => {
    onClose = vi.fn()
    onRetry = vi.fn()
  })
  it('renders the NO-GO status banner with the locked message', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          type: 'policy_blocked',
          reasons: ['force_push_disallowed'],
          message: 'push blocked by policy: reasons=force_push_disallowed',
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const banner = inPortal().getByTestId('push-policy-modal-status-banner')
    expect(banner).toHaveTextContent(/blocked by branch protection/i)
    expect(banner).toHaveTextContent(/cannot be overridden/i)
  })

  it('renders a blocked mark (not a checkbox) for every reason on the BLOCK path', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          type: 'policy_blocked',
          reasons: ['force_push_disallowed', 'force_push_user_restricted'],
          message: 'push blocked by policy',
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    for (const code of ['force_push_disallowed', 'force_push_user_restricted']) {
      const toggle = inPortal().getByTestId(`push-policy-reason-toggle-${code}`)
      expect(toggle).toHaveAttribute('data-state', 'blocked')
      expect(toggle).toBeDisabled()
    }
  })

  it('disables the push button with a Blocked label', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          type: 'policy_blocked',
          reasons: ['force_push_disallowed'],
          message: 'push blocked by policy',
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const transmit = inPortal().getByTestId('push-policy-modal-transmit')
    expect(transmit).toBeDisabled()
    expect(transmit).toHaveTextContent(/blocked/i)
  })

  it('renders the "branch protection forbids" footer copy', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          type: 'policy_blocked',
          reasons: ['force_push_disallowed'],
          message: 'push blocked by policy',
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const progress = inPortal().getByTestId('push-policy-modal-progress')
    expect(progress).toHaveTextContent(/branch protection forbids/i)
  })

  it('does not call onRetry even when transmit is clicked (defence-in-depth)', () => {
    render(
      <PushPolicyModal
        detail={makeDetail({
          type: 'policy_blocked',
          reasons: ['force_push_disallowed'],
          message: 'push blocked by policy',
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    const transmit = inPortal().getByTestId('push-policy-modal-transmit')
    fireEvent.click(transmit)  // disabled, but defence-in-depth check
    expect(onRetry).not.toHaveBeenCalled()
  })
})


describe('PushPolicyModal — fresh detail resets ticked state', () => {
  it('clears the ticked set when a new detail object lands', () => {
    const onClose = vi.fn()
    const onRetry = vi.fn()
    const initial = makeDetail({
      reasons: ['protected_branch'],
    })

    const { rerender } = render(
      <PushPolicyModal
        detail={initial}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    fireEvent.click(
      inPortal().getByTestId('push-policy-reason-toggle-protected_branch'),
    )
    expect(
      inPortal().getByTestId('push-policy-reason-toggle-protected_branch'),
    ).toHaveAttribute('data-state', 'checked')

    // Operator cancels, then a new detail (e.g. they hit Push again
    // and got a different reason set) lands.  Previous ticks must NOT
    // leak into the new modal — they belong to a stale attempt.
    rerender(
      <PushPolicyModal
        detail={makeDetail({
          reasons: ['protected_branch', 'requires_approvals'],
        })}
        isPending={false}
        onClose={onClose}
        onRetry={onRetry}
      />,
    )
    expect(
      inPortal().getByTestId('push-policy-reason-toggle-protected_branch'),
    ).toHaveAttribute('data-state', 'unchecked')
    expect(
      inPortal().getByTestId('push-policy-reason-toggle-requires_approvals'),
    ).toHaveAttribute('data-state', 'unchecked')
  })
})
