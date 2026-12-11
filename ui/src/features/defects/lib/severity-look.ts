import { severityAccent, type SeverityAccent } from '@/features/quality/lib/source-display'

/**
 * The register's severities drawn in the app's one heat ramp (Quality's): a blocker reads as a
 * critical finding, a major as a high one, a minor as a low one. A value outside the vocabulary
 * (`none`, `several`) gets the neutral look — it is a gap in the register, not a level of harm.
 */
const ON_THE_RAMP: Record<string, string> = { blocker: 'critical', major: 'high', minor: 'low' }

export function defectSeverityAccent(severity: string): SeverityAccent {
  return severityAccent(ON_THE_RAMP[severity] ?? 'unknown')
}

export function severityWord(severity: string): string {
  if (severity === 'none') return 'no severity'
  if (severity === 'several') return 'several severities'
  return severity
}
