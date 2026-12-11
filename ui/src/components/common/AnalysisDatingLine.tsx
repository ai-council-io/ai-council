import { cn } from '@/lib/utils'
import { describeAnalysis, type AnalysisDating } from '@/lib/analysis-provenance'

interface AnalysisDatingLineProps {
  /** The source's display name, e.g. "SonarQube". */
  source: string
  dating: AnalysisDating
  className?: string
  testId?: string
}

/**
 * Which code an external analysis describes, in one line: its date and commit (the full revision
 * on hover), in a warning tone when that commit is not the one Council analysed. One component, so
 * the project page and the Metrics tab cannot show the same fact two ways.
 */
export function AnalysisDatingLine({ source, dating, className, testId }: AnalysisDatingLineProps) {
  return (
    <p
      className={cn(className, dating.current === false && 'text-amber-600 dark:text-amber-400')}
      title={dating.revision ?? undefined}
      data-testid={testId}
    >
      {describeAnalysis(source, dating)}
    </p>
  )
}
