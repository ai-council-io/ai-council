import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { NO_LIMITS } from '@/features/profile/lib/context-delivery'

const { useMemberContextDelivery, mutate } = vi.hoisted(() => ({
  useMemberContextDelivery: vi.fn(),
  mutate: vi.fn(),
}))

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))
vi.mock('../api/use-member-context-delivery', () => ({
  useMemberContextDelivery: (...args: unknown[]) => useMemberContextDelivery(...args),
  useSetMemberContextDelivery: () => ({ mutate, isPending: false }),
}))

import { MemberContextDeliveryCard } from './MemberContextDeliveryCard'

function renderCard(props: Partial<{
  canView: boolean; canEdit: boolean; targetIsManagerOutOfReach: boolean
}> = {}) {
  return render(
    <MemberContextDeliveryCard
      companyId="co-1"
      userId="u-2"
      label="bob@example.com"
      canView={props.canView ?? true}
      canEdit={props.canEdit ?? true}
      targetIsManagerOutOfReach={props.targetIsManagerOutOfReach ?? false}
    />,
  )
}

// ADR-149: a member's limits are read with User Management · View, changed with · Edit, and a
// manager's are changed by a manager — the gateway's rule, mirrored.
describe('MemberContextDeliveryCard', () => {
  beforeEach(() => {
    mutate.mockReset()
    useMemberContextDelivery.mockReset()
    useMemberContextDelivery.mockReturnValue({
      data: { ...NO_LIMITS, file_knowledge: 4000 }, isLoading: false, error: null,
    })
  })

  it('asks for nothing and shows nothing without User Management · View', () => {
    renderCard({ canView: false })
    expect(useMemberContextDelivery).toHaveBeenLastCalledWith('co-1', 'u-2', false)
    expect(screen.queryByTestId('context-delivery-card')).toBeNull()
  })

  it('shows a reader the member\'s limits and says which grant changes them', () => {
    renderCard({ canEdit: false })
    expect(screen.getByLabelText('Knowledge for a file, characters')).toHaveValue('4000')
    expect(screen.queryByRole('button', { name: 'Save limits' })).toBeNull()
    expect(screen.getByTestId('member-context-delivery-note')).toHaveTextContent('User Management · Edit')
  })

  it("leaves a manager's limits to managers, and says so", () => {
    renderCard({ targetIsManagerOutOfReach: true })
    expect(screen.queryByRole('button', { name: 'Save limits' })).toBeNull()
    expect(screen.getByTestId('member-context-delivery-note')).toHaveTextContent('only a company manager')
  })

  it('an editor saves the member\'s limits', () => {
    renderCard()
    const group = screen.getByRole('radiogroup', { name: 'Rules with every prompt' })
    fireEvent.click(within(group).getByRole('radio', { name: 'Off' }))
    fireEvent.click(screen.getByRole('button', { name: 'Save limits' }))
    expect(mutate).toHaveBeenCalledTimes(1)
    expect(mutate.mock.calls[0][0]).toEqual({ ...NO_LIMITS, file_knowledge: 4000, rules_per_prompt: 0 })
  })

  it('a failed read says why instead of showing empty limits', () => {
    useMemberContextDelivery.mockReturnValue({
      data: undefined, isLoading: false,
      error: { isAxiosError: true, response: { data: { detail: 'Member not found' } } },
    })
    renderCard()
    expect(screen.getByTestId('context-delivery-error')).toHaveTextContent('Member not found')
  })
})
