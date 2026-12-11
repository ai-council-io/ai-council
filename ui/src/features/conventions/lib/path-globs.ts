/** One glob per line, blanks dropped. The single reading of this text — a second
 *  one in a consumer would let a rule bind in the editor and not in delivery.
 *  Lives outside ConventionForm.tsx so that file exports components only (a
 *  component module that also exports a function defeats React fast refresh). */
export function parseGlobs(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trim())
    .filter((line) => line.length > 0)
}
