import { type ClassValue, clsx } from 'clsx'
import { twMerge } from 'tailwind-merge'

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

/**
 * Treat the string "null", empty string, and undefined as null.
 * Neo4j stores literal "null" for missing values and the API passes them through.
 */
export function denull<T>(value: T): T | null {
  if (value === 'null' || value === '' || value === undefined) return null
  return value
}
