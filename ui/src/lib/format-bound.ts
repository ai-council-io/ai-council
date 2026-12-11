/**
 * A statistical bound as a person compares it (R-KR-20): three decimals, or two significant digits
 * below 0.01 so that a small false rate is not rounded to a zero it is not — 0.00077, not 0.001.
 */
export function formatBound(value: number): string {
  if (value === 0) return '0'
  return value >= 0.01 ? value.toFixed(3) : value.toPrecision(2)
}
