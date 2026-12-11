import { cn } from '@/lib/utils'
import { BrainCircuit } from 'lucide-react'

interface LogoProps {
  collapsed?: boolean
  className?: string
}

export function Logo({ collapsed, className }: LogoProps) {
  return (
    <div className={cn('flex items-center gap-2', className)}>
      <BrainCircuit className="h-6 w-6 shrink-0 text-primary" />
      {!collapsed && <span className="text-lg font-bold tracking-tight">AI Council</span>}
    </div>
  )
}
