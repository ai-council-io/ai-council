import type { BindingConditions } from '../api/use-conventions'

// Parsed out of ConventionForm.tsx so that file exports only its component
// (Fast Refresh); three callers need the parse without the form.

export function parseBindingConditions(bindingJson: string): BindingConditions | null {
  if (!bindingJson.trim()) return null
  try {
    return JSON.parse(bindingJson) as BindingConditions
  } catch {
    return null
  }
}
