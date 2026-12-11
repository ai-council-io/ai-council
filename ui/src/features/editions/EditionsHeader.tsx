import type { ReactNode } from 'react'

/** The head of Settings → Editions in either build: the trail, the edition it runs, one paragraph. */
export function EditionsHeader({ title, children }: { title: string; children: ReactNode }) {
  return (
    <header>
      <div className="mb-3 flex items-baseline gap-4">
        <span className="font-mono text-xs tracking-[0.2em] text-muted-foreground/60">settings</span>
        <span className="text-muted-foreground/30">/</span>
        <span className="font-mono text-xs tracking-[0.2em] text-muted-foreground/60">editions</span>
      </div>
      <h1 className="text-3xl font-semibold leading-[1.05] tracking-tight sm:text-4xl">{title}</h1>
      <p className="mt-4 max-w-2xl text-sm leading-relaxed text-muted-foreground">{children}</p>
    </header>
  )
}

/** The frame both builds' Editions pages sit in. */
export function EditionsFrame({ children }: { children: ReactNode }) {
  return <div className="mx-auto max-w-4xl p-4 sm:p-8 md:p-12">{children}</div>
}
