import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, within } from '@testing-library/react'
import { SmellDeltaModal } from './SmellDeltaModal'
import type {
  SmellDeltaViolation,
  SmellDeltaViolationDetail,
} from '@/types/api'

// SmellDeltaModal — pre-MR critical-smell gate (T-WD-011).
//
// One render path — STATUS: BLOCKED, no override (smells are
// structural defects, no admin bypass exists).  Tests pin the
// vocabulary (blocked / fix in code / no override available),
// the per-row metadata sub-bullets (file_path, entity_fqn), and
// the absence of an override button regardless of caller role.


function makeViolation(
  overrides: Partial<SmellDeltaViolation> = {},
): SmellDeltaViolation {
  return {
    smell_type: 'god_class',
    severity: 'critical',
    description: 'too big',
    file_path: 'src/foo.py',
    entity_fqn: 'proj::module/src.foo',
    ...overrides,
  }
}


function makeDetail(
  overrides: Partial<SmellDeltaViolationDetail> = {},
): SmellDeltaViolationDetail {
  return {
    type: 'smell_delta_violation',
    violations: [makeViolation()],
    message: 'push blocked by critical smells: ...',
    ...overrides,
  }
}


// Radix Portal — query off document.body.
function inPortal() {
  return within(document.body)
}


describe('SmellDeltaModal — render guard', () => {
  it('renders nothing when detail is null', () => {
    const { container } = render(
      <SmellDeltaModal detail={null} onClose={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
    expect(
      document.body.querySelector('[data-testid="smell-delta-modal"]'),
    ).toBeNull()
  })
})


describe('SmellDeltaModal — content rendering', () => {
  it('renders the BLOCKED status banner with violation count (singular)', () => {
    render(<SmellDeltaModal detail={makeDetail()} onClose={vi.fn()} />)
    const banner = inPortal().getByTestId('smell-delta-modal-status-banner')
    expect(banner).toHaveTextContent(/push blocked/i)
    expect(banner).toHaveTextContent(/1 critical-severity smell refuses/i)
  })

  it('pluralises the violation count', () => {
    render(
      <SmellDeltaModal
        detail={makeDetail({
          violations: [
            makeViolation({ smell_type: 'a' }),
            makeViolation({ smell_type: 'b' }),
          ],
        })}
        onClose={vi.fn()}
      />,
    )
    const banner = inPortal().getByTestId('smell-delta-modal-status-banner')
    expect(banner).toHaveTextContent(/2 critical-severity smells/i)
  })

  it('renders one row per smell with smell_type + severity + description', () => {
    render(
      <SmellDeltaModal
        detail={makeDetail({
          violations: [
            makeViolation({
              smell_type: 'god_class',
              description: 'too big',
            }),
            makeViolation({
              smell_type: 'long_method',
              description: 'too long',
              entity_fqn: 'proj::module/src.bar',
            }),
          ],
        })}
        onClose={vi.fn()}
      />,
    )
    const row1 = inPortal().getByTestId('smell-delta-violation-god_class')
    expect(row1).toHaveTextContent('god_class')
    expect(row1).toHaveTextContent('critical')
    expect(row1).toHaveTextContent('too big')

    const row2 = inPortal().getByTestId('smell-delta-violation-long_method')
    expect(row2).toHaveTextContent('long_method')
    expect(row2).toHaveTextContent('too long')
  })

  it('renders file_path and entity_fqn as meta sub-bullets', () => {
    render(
      <SmellDeltaModal
        detail={makeDetail({
          violations: [
            makeViolation({
              smell_type: 'with_meta',
              file_path: 'src/foo.py',
              entity_fqn: 'proj::module/src.foo',
            }),
          ],
        })}
        onClose={vi.fn()}
      />,
    )
    const meta = inPortal().getByTestId(
      'smell-delta-violation-with_meta-meta',
    )
    expect(meta).toHaveTextContent('src/foo.py')
    expect(meta).toHaveTextContent('proj::module/src.foo')
  })

  it('omits the meta block entirely when both metadata fields are empty', () => {
    render(
      <SmellDeltaModal
        detail={makeDetail({
          violations: [
            makeViolation({
              smell_type: 'no_meta',
              file_path: '',
              entity_fqn: '',
            }),
          ],
        })}
        onClose={vi.fn()}
      />,
    )
    expect(
      inPortal().queryByTestId('smell-delta-violation-no_meta-meta'),
    ).toBeNull()
  })
})


describe('SmellDeltaModal — no-override semantics', () => {
  it('never renders an override button (smells have no bypass path)', () => {
    render(<SmellDeltaModal detail={makeDetail()} onClose={vi.fn()} />)
    // Defensive: there is NO data-testid for an override button
    // anywhere in this modal — the pattern parallels the must-modal
    // for non-admin callers, but UNCONDITIONAL.
    expect(
      document.body.querySelector('[data-testid$="-override"]'),
    ).toBeNull()
    const progress = inPortal().getByTestId('smell-delta-modal-progress')
    expect(progress).toHaveTextContent(/no override available/i)
    expect(progress).toHaveTextContent(/fix in code/i)
  })

  it('cancel button calls onClose', () => {
    const onClose = vi.fn()
    render(<SmellDeltaModal detail={makeDetail()} onClose={onClose} />)
    fireEvent.click(inPortal().getByTestId('smell-delta-modal-cancel'))
    expect(onClose).toHaveBeenCalledOnce()
  })
})
