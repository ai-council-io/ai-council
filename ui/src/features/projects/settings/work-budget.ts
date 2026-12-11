/** What one unit of an agent's work is called: an entry, a ticket. */
export interface WorkUnit {
  one: string
  many: string
}

/** The budget as typed: empty is no limit; anything else must be a whole number of 1 or more. */
export function readBudget(typed: string, unit: WorkUnit): { value: number | null; problem: string } {
  const text = typed.trim()
  if (text === '') return { value: null, problem: '' }
  if (!/^\d+$/.test(text) || Number(text) < 1) {
    return {
      value: null,
      problem: `A daily budget is a whole number of ${unit.many}, 1 or more. To stop the work, switch it off.`,
    }
  }
  return { value: Number(text), problem: '' }
}
