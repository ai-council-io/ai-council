/**
 * What System health does NOT watch, said on the tab whose signals it limits.
 *
 * A green tab means "the watched targets are fine", and a reader who does not know what is
 * unwatched will read it as "the stack is fine" — so each blind spot is said beside the signals
 * it limits, one paragraph per thing watched, on that thing's tab rather than in a list at the
 * end of a page nobody scrolls to.
 */

import type { ReactNode } from 'react'

function Datastores({ watched }: { watched: number }) {
  return (
    <p>
      Prometheus scrapes{' '}
      <span className="tabular-nums text-foreground">{watched}</span> targets —
      the application services. <span className="text-foreground">A datastore is
      watched only through the service that owns it:</span> Neo4j Community exposes
      no metrics endpoint, and Qdrant, PostgreSQL, NATS and Redis carry no scrape job.
      So graph-service asks Neo4j, state-service its PostgreSQL database and
      vector-service Qdrant every 30 seconds, with the check their readiness runs, and{' '}
      <code className="font-mono text-xs">DatastoreUnreachable</code> fires after three
      minutes without an answer. Temporal&apos;s database, a bundled analyzer&apos;s, Redis and NATS
      are asked by nobody here, and a datastore whose owner is down shows as that
      service being down, not as itself.
    </p>
  )
}

function ReportedFields() {
  return (
    <p>
      Agent impediments reads what the host jobs REPORTED. A host worker older than
      that field reports an empty list, and{' '}
      <span className="text-foreground">an old worker and a healthy run look
      the same there</span> — the contract version is deliberately not bumped
      for an observability field, because a bump makes the whole host queue
      refuse until the worker is restarted.
    </p>
  )
}

function RestartCauses() {
  return (
    <p>
      A restart is reported; its <span className="text-foreground">cause is
      not</span>. An out-of-memory kill, a deploy and a crash look the same from
      Prometheus. The difference lives in Docker —{' '}
      <code className="font-mono text-xs">
        docker inspect &lt;ctr&gt; --format &apos;&#123;&#123;.State.OOMKilled&#125;&#125;&apos;
      </code>{' '}
      — and it is overwritten by the next restart.
    </p>
  )
}

function HostProcesses() {
  return (
    <p>
      The two host processes that spawn claude — claude-bridge and agent-job-worker —
      are scraped on the AI Council host: this tab shows whether each answers and how
      its latest claude call ended, and{' '}
      <code className="font-mono text-xs">ModelUnreachable</code> fires when a process
      made three calls in half an hour and none was answered.{' '}
      <span className="text-foreground">What this tab cannot see:</span> a process that made
      no call is not measured, not healthy — the model is asked by real calls and by
      the person who presses the check, never on a schedule, so a quiet installation
      whose address went down shows it on the next call. The agents, local or on a VM,
      are not scraped; their turns show in each task&apos;s own chat.
    </p>
  )
}

function OutsideWorkers() {
  return (
    <p>
      A hand-deployed
      scan worker is not scraped either.{' '}
      <span className="text-foreground">A missing worker is still watched:</span> Temporal
      counts every job that waited out its pickup budget with nobody to take it, and{' '}
      <code className="font-mono text-xs">JobNotPickedUp</code> fires on that count and
      stays for 24 hours. What that count cannot see is a worker that took a job and
      failed it — the job&apos;s own record says why. A knowledge review is where that case
      is told apart: a worker older than this release takes the job and cannot run it, and
      the Knowledge review tab names it at once — on its mark too — as waiting for a worker.
      No alert fires on that wait;{' '}
      <code className="font-mono text-xs">KnowledgeReviewNotWatched</code> fires only when
      nobody reads the review queue&apos;s health at all. And{' '}
      <code className="font-mono text-xs">WorkflowKeepsFailing</code> deliberately
      leaves out a burst of failures inside one hour, which is what a restart looks
      like.
    </p>
  )
}

function ExternalAnalyzer() {
  return (
    <p>
      An external analyzer is checked from inside the stack every five minutes, with the
      token AI Council holds and the call a scan makes first —{' '}
      <code className="font-mono text-xs">ExternalAnalysisSourceNotOperational</code> names
      the verdict. <span className="text-foreground">What that check cannot see</span> is
      a token the server accepts while a scan still fails later (a build error, a failed
      background task): that cause is in the analysis run&apos;s own record. A failure
      shorter than 15 minutes — an analyzer restarting during a deploy — is not reported,
      and when the stored connection cannot be read at all the verdict is withheld and{' '}
      <code className="font-mono text-xs">ExternalAnalysisSourceNotJudged</code> fires
      instead.
    </p>
  )
}

function DiskSpace() {
  return (
    <p>
      Disk space is watched on <span className="text-foreground">one filesystem</span>:
      the one holding the clones, which on a single-host install is also where every
      database writes.{' '}
      <code className="font-mono text-xs">ClonesFilesystemLow</code> fires below 10 GiB
      or 12 % free,{' '}
      <code className="font-mono text-xs">ClonesFilesystemCritical</code> below 4 GiB,
      and <code className="font-mono text-xs">ClonesFilesystemFillingUp</code> when, at
      the rate of the last six hours, it runs out within a day. None of them says what
      holds the space, and any other filesystem — docker&apos;s own data, a database
      volume elsewhere — is not measured at all. A branch mirror that keeps
      failing or falling behind its forge is{' '}
      <code className="font-mono text-xs">BranchMirrorKeepsFallingBehind</code>; the
      words git failed with are in the orchestrator log, not here.
    </p>
  )
}

function AlertChannel() {
  return (
    <p>
      Alerts fire into Prometheus only. There is no mail, chat or paging channel
      configured, so this page is the one place they arrive — and only while
      somebody is looking at it.
    </p>
  )
}

function Spots({ children }: { children: ReactNode }) {
  return (
    <section className="space-y-4">
      <h2 className="text-base font-semibold tracking-tight">What this does not watch</h2>
      <div className="border-l border-border/50 pl-5 space-y-3 text-sm text-muted-foreground leading-relaxed">
        {children}
      </div>
    </section>
  )
}

/** The alert rules' limits: what Prometheus scrapes, what a restart hides, what fires nowhere. */
export function AlertsBlindSpots({ watched }: { watched: number }) {
  return (
    <Spots>
      <Datastores watched={watched} />
      <RestartCauses />
      <OutsideWorkers />
      <ExternalAnalyzer />
      <DiskSpace />
      <AlertChannel />
    </Spots>
  )
}

function ComputerReports() {
  return (
    <p>
      A computer reports when AI Council&apos;s hooks are installed on it with an API key, and again
      each time an agent with AI Council&apos;s hooks starts a session and the hooks check for an update.
      <span className="text-foreground"> Between reports a computer shows its last one</span>; one
      silent past the set time is shown as not heard from, never as working, and an install linked to
      a working copy of AI Council reports only when it is installed again. What an agent can do is the
      hook program&apos;s own declaration, not a run watched live. AI Council never learns a
      computer&apos;s name: it is a random id, shown here by the owner of the key that installed it. A
      person can remove their own computer in Profile; it comes back with its next report.
    </p>
  )
}

export function MachinesBlindSpots() {
  return (
    <Spots>
      <ComputerReports />
    </Spots>
  )
}

export function ClaudeCliBlindSpots() {
  return (
    <Spots>
      <HostProcesses />
    </Spots>
  )
}

export function JobsBlindSpots() {
  return (
    <Spots>
      <ReportedFields />
    </Spots>
  )
}
