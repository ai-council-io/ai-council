import type { ReactNode, Ref } from 'react'
import { cn } from '@/lib/utils'

interface WorkPageProps {
  header: ReactNode
  children: ReactNode
}

export function WorkPage({ header, children }: WorkPageProps) {
  return (
    <div className="flex h-full min-h-0 min-w-0 flex-col gap-2 overflow-hidden pb-3 pt-4 lg:gap-3 lg:pb-5 lg:pt-6">
      {header}
      {children}
    </div>
  )
}

interface WorkPageHeaderProps {
  title: string
  icon?: ReactNode
  summary?: ReactNode
  tools?: ReactNode
  children?: ReactNode
  focusRef?: Ref<HTMLHeadingElement>
  detailOpen: boolean
  testId?: string
}

export function WorkPageHeader({ title, icon, summary, tools, children, focusRef, detailOpen, testId }: WorkPageHeaderProps) {
  return (
    <div
      data-testid={testId}
      className={cn(
        // Move the scrollport edge up one pixel while keeping the content in place.
        'flex -mt-px max-h-[calc(50%+1px)] shrink-0 flex-col gap-3 overflow-y-auto px-4 pt-px lg:gap-4 lg:px-6 [&>*]:shrink-0',
        detailOpen && 'hidden lg:flex',
      )}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          {icon}
          <h1 ref={focusRef} tabIndex={-1} className="text-2xl font-bold">{title}</h1>
          {summary}
        </div>
        {tools}
      </div>
      {children}
    </div>
  )
}

interface SplitViewProps {
  list: ReactNode
  detail?: ReactNode
}

export function SplitView({ list, detail }: SplitViewProps) {
  return (
    <div className="flex min-h-0 flex-1 px-3 lg:px-5">
      <div className={cn(
        'min-w-0',
        detail ? 'hidden shrink-0 lg:block lg:w-2/5 xl:w-[34%]' : '-mr-2 flex-1',
      )}>
        {list}
      </div>
      {detail && <div className="min-w-0 flex-1 p-1">{detail}</div>}
    </div>
  )
}
