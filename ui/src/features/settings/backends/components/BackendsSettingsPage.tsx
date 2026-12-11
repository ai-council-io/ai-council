import { useState, type ReactNode } from 'react'
import { Check, Copy } from 'lucide-react'
import { toast } from 'sonner'

// T7.6 Vendor auth flow UI (ADR-026 §3 / §5).
//
// Strict reading of ADR-025 §1.6 — "All LLM API keys and git credentials
// stay on the developer's VM — Council does not see them" — means we don't
// take vendor API keys through Council. This page is INSTRUCTIONS-ONLY:
// it tells the user exactly what to do on their VM (where the agent +
// CLIs actually live) and provides copy-paste-friendly snippets. No
// form posts, no credential transit through api-gateway.
//
// The push-through automation (paste in UI → POST to council-agent → write
// env file on VM) is a future iteration if user feedback demands it.
// For now, transparency + clear instructions beat a leaky abstraction.

// --------------------------------------------------------------------------- #
// Shared design primitives — match ForgesSettingsPage.tsx                     #
// --------------------------------------------------------------------------- #

function SectionIndex({ num, label }: { num: string; label: string }) {
  return (
    <div className="flex items-baseline gap-3">
      <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
        {num}
      </span>
      <h2 className="text-xl font-semibold tracking-tight">{label}</h2>
    </div>
  )
}

function CodeBlock({ children }: { children: string }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(children)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      toast.error('Clipboard write failed')
    }
  }
  return (
    <div className="relative group">
      <pre className="bg-muted/40 border border-border/60 rounded-sm p-3 pr-10 text-xs font-mono leading-relaxed overflow-x-auto whitespace-pre">
        <code>{children}</code>
      </pre>
      <button
        type="button"
        onClick={copy}
        aria-label="Copy snippet"
        className="absolute top-2 right-2 p-1.5 rounded-sm text-muted-foreground/60 hover:text-foreground hover:bg-background/80 opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity"
      >
        {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      </button>
    </div>
  )
}

function StepNum({ n }: { n: number }) {
  return (
    <span className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-border/60 font-mono text-[10px] tabular-nums text-muted-foreground/80 mt-0.5">
      {n}
    </span>
  )
}

// --------------------------------------------------------------------------- #
// Provider rows                                                               #
// --------------------------------------------------------------------------- #

function PathStep({ n, children }: { n: number; children: ReactNode }) {
  return (
    <li className="flex items-start gap-3">
      <StepNum n={n} />
      <span className="leading-relaxed">{children}</span>
    </li>
  )
}

function ClaudeSignInPath() {
  return (
    <div className="space-y-3">
      <h3 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
        Path A · sign in once (recommended)
      </h3>
      <ol className="space-y-2 text-sm">
        <PathStep n={1}>On your VM, as the user the agent runs under, run:</PathStep>
      </ol>
      <CodeBlock>{`sudo -u council-agent -H /opt/ai-council/bin/claude`}</CodeBlock>
      <ol className="space-y-2 text-sm">
        <PathStep n={2}>
          Type <code className="font-mono text-xs">/login</code>, follow the printed URL in your
          browser, complete the Anthropic flow and paste the verification code back into the
          terminal.
        </PathStep>
        <PathStep n={3}>Every task on this VM uses that sign-in — no env var to set.</PathStep>
      </ol>
    </div>
  )
}

const CLAUDE_API_KEY_SETTINGS = `# /home/council-agent/.claude/settings.json on your VM,
# owned by council-agent, mode 600:
{
  "env": {
    "ANTHROPIC_API_KEY": "sk-ant-…"
  }
}`

function ClaudeApiKeyPath() {
  return (
    <div className="space-y-3">
      <h3 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
        Path B · API key in the CLI settings
      </h3>
      <p className="text-sm text-muted-foreground leading-relaxed">
        For CI / unattended environments. Mint a key at{' '}
        <a
          href="https://console.anthropic.com/settings/keys"
          target="_blank"
          rel="noreferrer"
          className="font-mono text-xs underline underline-offset-2"
        >
          console.anthropic.com/settings/keys
        </a>
        , then put it in the settings of the user the agent runs under. That file also reaches
        a task&apos;s container, which a line in <code className="font-mono text-xs">config.env</code> does
        not. Your own model gateway goes in the same block:{' '}
        <code className="font-mono text-xs">ANTHROPIC_BASE_URL</code> and{' '}
        <code className="font-mono text-xs">ANTHROPIC_AUTH_TOKEN</code>, with{' '}
        <code className="font-mono text-xs">ANTHROPIC_MODEL</code> and each{' '}
        <code className="font-mono text-xs">ANTHROPIC_DEFAULT_*_MODEL</code> set to a model the
        gateway serves.
      </p>
      <CodeBlock>{CLAUDE_API_KEY_SETTINGS}</CodeBlock>
    </div>
  )
}

function ClaudeRow() {
  return (
    <section className="border-t border-border/60 pt-6">
      <div className="flex items-start justify-between gap-6 flex-wrap">
        <div className="space-y-3 min-w-0">
          <div className="flex items-center gap-3">
            <SectionIndex num="01" label="Claude Code" />
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/70">
              · Anthropic · OAuth or API key
            </span>
          </div>
          <p className="text-sm text-muted-foreground max-w-xl leading-relaxed">
            Run on your VM, then the bridge can spawn <code className="font-mono text-xs">claude</code>
            {' '}for workspace tasks. Two paths — pick the one that fits.
          </p>
        </div>
      </div>

      <div className="mt-6 grid grid-cols-[minmax(0,1fr)] gap-6 border-l border-border/50 pl-3 sm:ml-10 sm:pl-5">
        <ClaudeSignInPath />
        <ClaudeApiKeyPath />
      </div>
    </section>
  )
}

function CodexRow() {
  return (
    <section className="border-t border-border/60 pt-6">
      <div className="flex items-start justify-between gap-6 flex-wrap">
        <div className="space-y-3 min-w-0">
          <div className="flex items-center gap-3">
            <SectionIndex num="02" label="OpenAI Codex" />
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/70">
              · OpenAI or compat (ollama / vLLM)
            </span>
          </div>
          <p className="text-sm text-muted-foreground max-w-xl leading-relaxed">
            Default reads <code className="font-mono text-xs">OPENAI_API_KEY</code>. Custom OpenAI-compatible
            endpoints (ollama, vLLM, LM Studio) plug in via{' '}
            <code className="font-mono text-xs">~/.codex/config.toml</code> — generated by the
            bridge's <code className="font-mono text-xs">write_codex_config_file</code> at task spawn.
          </p>
        </div>
      </div>

      <div className="mt-6 grid grid-cols-[minmax(0,1fr)] gap-6 border-l border-border/50 pl-3 sm:ml-10 sm:pl-5">
        <div className="space-y-3">
          <h3 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
            Default · OpenAI key
          </h3>
          <p className="text-sm text-muted-foreground leading-relaxed">
            Mint at{' '}
            <a
              href="https://platform.openai.com/api-keys"
              target="_blank"
              rel="noreferrer"
              className="font-mono text-xs underline underline-offset-2"
            >
              platform.openai.com/api-keys
            </a>
            , expose to the agent process:
          </p>
          <CodeBlock>{`# append to /etc/council-agent/config.env on your VM:
OPENAI_API_KEY=sk-…`}</CodeBlock>
        </div>

        <div className="space-y-3">
          <h3 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
            Local model · ollama or LM Studio
          </h3>
          <p className="text-sm text-muted-foreground leading-relaxed">
            Codex talks any OpenAI-compatible endpoint. Per-task config is
            generated automatically from the workspace settings, but a manual
            override goes in <code className="font-mono text-xs">~/.codex/config.toml</code>:
          </p>
          <CodeBlock>{`# ~/.codex/config.toml on your VM:
model = "llama-3"
model_provider = "custom_local"

[model_providers.custom_local]
name = "Local Ollama"
base_url = "http://localhost:11434/v1"
wire_api = "responses"
env_key = "OLLAMA_API_KEY"`}</CodeBlock>
        </div>
      </div>
    </section>
  )
}

function GeminiRow() {
  return (
    <section className="border-t border-border/60 pt-6">
      <div className="flex items-start justify-between gap-6 flex-wrap">
        <div className="space-y-3 min-w-0">
          <div className="flex items-center gap-3">
            <SectionIndex num="03" label="Google Gemini" />
            <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/70">
              · API key or service account
            </span>
          </div>
          <p className="text-sm text-muted-foreground max-w-xl leading-relaxed">
            Reads <code className="font-mono text-xs">GEMINI_API_KEY</code> by default. For org accounts,
            use a Google service-account JSON via{' '}
            <code className="font-mono text-xs">GOOGLE_APPLICATION_CREDENTIALS</code>.
          </p>
        </div>
      </div>

      <div className="mt-6 grid grid-cols-[minmax(0,1fr)] gap-6 border-l border-border/50 pl-3 sm:ml-10 sm:pl-5">
        <div className="space-y-3">
          <h3 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
            Default · API key
          </h3>
          <p className="text-sm text-muted-foreground leading-relaxed">
            Mint at{' '}
            <a
              href="https://aistudio.google.com/apikey"
              target="_blank"
              rel="noreferrer"
              className="font-mono text-xs underline underline-offset-2"
            >
              aistudio.google.com/apikey
            </a>
            , expose to the agent process:
          </p>
          <CodeBlock>{`# append to /etc/council-agent/config.env on your VM:
GEMINI_API_KEY=AIza…`}</CodeBlock>
        </div>

        <div className="space-y-3">
          <h3 className="font-mono text-[11px] uppercase tracking-[0.18em] text-muted-foreground">
            Service account · Vertex AI / org workloads
          </h3>
          <CodeBlock>{`# Place the JSON on your VM, then append to /etc/council-agent/config.env:
GOOGLE_APPLICATION_CREDENTIALS=/etc/council-agent/gemini-sa.json`}</CodeBlock>
        </div>
      </div>
    </section>
  )
}

// --------------------------------------------------------------------------- #
// Page                                                                        #
// --------------------------------------------------------------------------- #

export default function BackendsSettingsPage() {
  return (
    <div className="mx-auto max-w-4xl p-8 md:p-12">
      {/* Manifest header — matches ForgesSettingsPage */}
      <header className="mb-10">
        <div className="flex items-baseline gap-4 mb-3">
          <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
            settings
          </span>
          <span className="text-muted-foreground/30">/</span>
          <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">
            ai-backends
          </span>
        </div>

        <h1 className="text-4xl font-semibold tracking-tight leading-[1.05]">
          AI backend access
        </h1>

        <p className="mt-4 max-w-2xl text-sm text-muted-foreground leading-relaxed">
          Vendor credentials live on your VM, not on AI Council. Pick one or more
          providers below; follow the instructions on your developer machine.
          The bridge picks them up automatically when a workspace task spawns.
        </p>

        {/* Privacy ledger strip — matches ADR-025 §1.6 */}
        <div className="mt-6 flex items-center gap-x-6 gap-y-2 text-xs font-mono uppercase tracking-[0.18em] flex-wrap border-t border-b border-border/60 py-3">
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">scope</span>
            <span className="text-foreground">vm-local</span>
          </span>
          <span className="text-muted-foreground/30">·</span>
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">transit</span>
            <span className="text-foreground">none through AI Council</span>
          </span>
          <span className="text-muted-foreground/30">·</span>
          <span className="flex items-center gap-2">
            <span className="text-muted-foreground/60">storage</span>
            <span className="text-foreground">your vm only</span>
          </span>
        </div>
      </header>

      <div className="space-y-10">
        <ClaudeRow />
        <CodexRow />
        <GeminiRow />
      </div>

      {/* Footer colophon — editorial detail */}
      <footer className="mt-16 border-t border-border/40 pt-4 flex items-center justify-between">
        <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
          ai council · backends · auth
        </span>
        <span className="font-mono text-[10px] uppercase tracking-[0.22em] text-muted-foreground/50">
          vm-local · never council-stored
        </span>
      </footer>

    </div>
  )
}
