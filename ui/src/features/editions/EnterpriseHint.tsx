import { ArrowUpRight, Layers } from 'lucide-react'
import { useUiExtension } from '@/app/extension'
import { EDITIONS_URL, featureNames, featuresAt, type HintPlace } from './catalog'

/** The open build's hint: one quiet line naming what the place would offer, and where to learn more. */
export function OpenEnterpriseHint({ place }: { place: HintPlace }) {
  const names = featureNames(featuresAt(place).map((feature) => feature.name))
  return (
    <p className="flex items-start gap-2 text-xs leading-relaxed text-muted-foreground">
      <Layers className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
      <span className="min-w-0">
        Available in AI Council Enterprise: {names}.{' '}
        <a
          href={EDITIONS_URL}
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-0.5 whitespace-nowrap font-medium text-foreground underline-offset-4 hover:underline focus-visible:underline"
        >
          Learn more
          <ArrowUpRight className="h-3 w-3" aria-hidden="true" />
        </a>
      </span>
    </p>
  )
}

/** What a place says about the paid features it would offer, as this build says it: the open line, or what a paid build gives. */
export function EnterpriseHint({ place }: { place: HintPlace }) {
  const { editions } = useUiExtension()
  const Hint = editions?.Hint ?? OpenEnterpriseHint
  return <Hint place={place} />
}
