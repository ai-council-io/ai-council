import { useState, useCallback, type ComponentProps } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkBreaks from 'remark-breaks'
import remarkGfm from 'remark-gfm'
import { cn } from '@/lib/utils'
import { Check, Copy } from 'lucide-react'
import { MermaidDiagram } from './MermaidDiagram'

function CodeBlock({ className, children }: { className?: string; children: string }) {
  const [copied, setCopied] = useState(false)

  const handleCopy = useCallback(() => {
    navigator.clipboard.writeText(children.trim())
    setCopied(true)
    setTimeout(() => setCopied(false), 2000)
  }, [children])

  const language = className?.replace('language-', '') ?? ''

  return (
    <div className="group relative my-3 rounded-lg bg-zinc-950 dark:bg-zinc-900">
      <div className="flex items-center justify-between rounded-t-lg border-b border-zinc-800 px-4 py-1.5 text-xs text-zinc-400">
        <span>{language || 'code'}</span>
        <button
          onClick={handleCopy}
          className="flex items-center gap-1 rounded px-1.5 py-0.5 transition-colors hover:bg-zinc-800"
        >
          {copied ? <Check className="h-3 w-3" /> : <Copy className="h-3 w-3" />}
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
      <pre className="overflow-x-auto p-4 text-sm leading-relaxed text-zinc-100">
        <code>{children}</code>
      </pre>
    </div>
  )
}

type MarkdownProps = {
  content: string
  className?: string
  /** Use relaxed spacing for chat-style content */
  relaxed?: boolean
  /** Disable mermaid rendering (e.g. during streaming when code is incomplete) */
  disableMermaid?: boolean
  /** Treat single newlines as <br> (useful for pre-formatted text like conventions) */
  breaks?: boolean
}

type Renderers = NonNullable<ComponentProps<typeof ReactMarkdown>['components']>

/**
 * The element renderers, built once per variant at module load — never inside the component.
 * react-markdown uses each of them as an element TYPE, so a renderer created during a render is
 * a new component type on every render, and React unmounts and remounts everything it drew
 * whenever anything above re-renders: a code block lost its "Copied" state, and a diagram was
 * laid out again from scratch (ELK, up to half a second each) with its full-screen view closed.
 * Measured in Chrome 2026-09-28 on a knowledge entry: two layouts per opening, the first thrown away.
 */
function renderers({ diagrams }: { diagrams: boolean }): Renderers {
  return {
    code({ className: codeClassName, children, ...props }) {
      const isInline = !codeClassName && typeof children === 'string' && !children.includes('\n')
      if (isInline) {
        // The chip IS the inline-code look. The typography plugin adds its own on
        // top — a literal backtick before and after, and weight 600 — so every
        // inline identifier rendered as "`name`" in bold inside the chip, on every
        // Markdown surface. Its `::before`/`::after` and weight are switched off
        // here, where the element's look is owned (index.css binds the plugin's
        // colours and leaves code to this component on purpose).
        //
        // A path or a long identifier has no space to break at, so the chip may break
        // anywhere — otherwise it runs past its column on a narrow screen — and a
        // broken chip keeps its padding and corners on both lines.
        return (
          <code
            className="rounded bg-muted px-1.5 py-0.5 font-mono text-sm font-normal [overflow-wrap:anywhere] box-decoration-clone before:content-none after:content-none"
            {...props}
          >
            {children}
          </code>
        )
      }
      const language = codeClassName?.replace('language-', '') ?? ''
      if (language === 'mermaid' && diagrams) {
        return <MermaidDiagram chart={String(children).replace(/\n$/, '')} className="my-3" />
      }
      return <CodeBlock className={codeClassName}>{String(children).replace(/\n$/, '')}</CodeBlock>
    },
    pre({ children }) {
      return <>{children}</>
    },
    a({ href, children, ...props }) {
      return (
        <a
          href={href}
          target="_blank"
          rel="noopener noreferrer"
          // A bare URL is one unbroken word: without a break anywhere it widens its column past a
          // phone's width (a 390 px knowledge panel scrolled sideways on one link).
          className="text-primary underline underline-offset-4 [overflow-wrap:anywhere] hover:text-primary/80"
          {...props}
        >
          {children}
        </a>
      )
    },
    table({ children, ...props }) {
      return (
        <div className="my-4 overflow-x-auto rounded-lg border">
          <table className="w-full text-sm" {...props}>{children}</table>
        </div>
      )
    },
    th({ children, ...props }) {
      return <th className="border-b bg-muted/50 px-4 py-2 text-left font-medium" {...props}>{children}</th>
    },
    td({ children, ...props }) {
      return <td className="border-b px-4 py-2" {...props}>{children}</td>
    },
  }
}

const WITH_DIAGRAMS = renderers({ diagrams: true })
const WITHOUT_DIAGRAMS = renderers({ diagrams: false })
const PLUGINS = [remarkGfm]
const PLUGINS_WITH_BREAKS = [remarkGfm, remarkBreaks]

export function Markdown({ content, className, relaxed, disableMermaid, breaks }: MarkdownProps) {
  return (
    <div className={cn(
      'prose dark:prose-invert max-w-none',
      relaxed
        ? 'prose-base prose-p:my-3 prose-li:my-1 prose-headings:mt-5 prose-headings:mb-2 prose-ul:my-2 prose-ol:my-2 prose-hr:my-4'
        : 'prose-sm',
      className,
    )}>
      <ReactMarkdown
        remarkPlugins={breaks ? PLUGINS_WITH_BREAKS : PLUGINS}
        components={disableMermaid ? WITHOUT_DIAGRAMS : WITH_DIAGRAMS}
      >
        {content}
      </ReactMarkdown>
    </div>
  )
}
