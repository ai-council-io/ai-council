import { ArrowUpRight } from 'lucide-react'
import { useUiExtension } from '@/app/extension'
import { EDITIONS_URL, ENTERPRISE_FEATURES, TRIAL_DAYS, type FeatureArea } from './catalog'
import { EditionsFrame, EditionsHeader } from './EditionsHeader'

const AREAS: readonly { area: FeatureArea; title: string; where: string }[] = [
  { area: 'integrations', title: 'Integrations', where: 'Git Forges, Ticket Sources and a project’s quality view' },
  { area: 'organisation', title: 'Organisation', where: 'Users & Access' },
  { area: 'operations', title: 'Operations', where: 'project settings and the installation itself' },
  { area: 'planning', title: 'Planning', where: 'a project’s Programs page' },
]

function FeatureLedger() {
  return (
    <section aria-labelledby="enterprise-heading" className="mt-12">
      <h2 id="enterprise-heading" className="text-xl font-semibold tracking-tight">
        What Enterprise adds
      </h2>
      <div className="mt-6 space-y-10">
        {AREAS.map(({ area, title, where }) => (
          <div key={area} className="grid gap-4 md:grid-cols-[12rem_1fr] md:gap-8">
            <div>
              <h3 className="text-sm font-semibold">{title}</h3>
              <p className="mt-1 text-xs leading-relaxed text-muted-foreground">Found in {where}.</p>
            </div>
            <ul className="divide-y divide-border/60 border-y border-border/60">
              {ENTERPRISE_FEATURES.filter((feature) => feature.area === area).map((feature) => (
                <li key={feature.id} className="grid gap-1 py-3 sm:grid-cols-[9rem_1fr] sm:gap-6">
                  <span className="text-sm font-medium">{feature.name}</span>
                  <span className="min-w-0 text-sm leading-relaxed text-muted-foreground">{feature.summary}</span>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </div>
    </section>
  )
}

function MovingToEnterprise() {
  return (
    <section aria-labelledby="moving-heading" className="mt-12">
      <h2 id="moving-heading" className="text-xl font-semibold tracking-tight">
        Moving to Enterprise
      </h2>
      <p className="mt-3 max-w-prose text-sm leading-relaxed text-muted-foreground">
        <span className="font-medium text-foreground">Your data stays.</span> Enterprise installs on the same
        machine and takes this installation over: its users, projects, analysis history and knowledge carry
        across, and you sign in with the same administrator password.
      </p>
    </section>
  )
}

function TrialLinks() {
  return (
    <div className="mt-12 flex flex-wrap items-center gap-x-6 gap-y-3 border-t border-border/60 pt-6">
      <a
        href={EDITIONS_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex h-9 items-center rounded-md bg-primary px-4 text-sm font-medium text-primary-foreground hover:bg-primary/90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
      >
        Request a {TRIAL_DAYS}-day trial
      </a>
      <a
        href={EDITIONS_URL}
        target="_blank"
        rel="noopener noreferrer"
        className="inline-flex items-center gap-1 text-sm font-medium underline-offset-4 hover:underline focus-visible:underline"
      >
        Learn more at aicouncil.io
        <ArrowUpRight className="h-3.5 w-3.5" aria-hidden="true" />
      </a>
    </div>
  )
}

function OpenEditionsPage() {
  return (
    <EditionsFrame>
      <EditionsHeader title="This installation runs AI Council Community">
        Community is the open-source edition: project analysis, AI chat, workspace tasks, knowledge review,
        GitHub and three built-in roles, for one company. AI Council Enterprise is a separate installation
        for organisations that need more than that.
      </EditionsHeader>
      <FeatureLedger />
      <MovingToEnterprise />
      <TrialLinks />
    </EditionsFrame>
  )
}

/** Settings → Editions, as this build says it: the open page, or the one a paid build gives. */
export default function EditionsPage() {
  const { editions } = useUiExtension()
  const Page = editions?.Page ?? OpenEditionsPage
  return <Page />
}
