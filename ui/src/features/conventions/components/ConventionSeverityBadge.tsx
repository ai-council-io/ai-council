import { Badge } from '@/components/ui/badge'

const severityColors: Record<string, string> = {
  must: 'bg-red-500/10 text-red-700 dark:text-red-400 border-red-500/30',
  should: 'bg-yellow-500/10 text-yellow-800 dark:text-yellow-400 border-yellow-500/30',
  note: 'bg-blue-500/10 text-blue-700 dark:text-blue-400 border-blue-500/30',
}

export function ConventionSeverityBadge({ severity }: { severity: string }) {
  return (
    <Badge variant="outline" className={severityColors[severity] ?? severityColors.note}>
      {severity}
    </Badge>
  )
}
