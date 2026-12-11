import type { BreadcrumbItem } from '@/types/api'
import { ChevronRight } from 'lucide-react'

interface EntityBreadcrumbProps {
  items: BreadcrumbItem[]
  onNavigate: (fqn: string) => void
}

const TYPE_ICONS: Record<string, string> = {
  Project: 'P',
  Repository: 'Repo',
  PythonPackage: 'Pkg',
  PythonModule: 'Mod',
  Class: 'Cls',
  Function: 'Fn',
}

export function EntityBreadcrumb({ items, onNavigate }: EntityBreadcrumbProps) {
  if (items.length === 0) return null

  return (
    <nav className="flex items-center gap-0.5 text-xs text-muted-foreground flex-wrap">
      {items.map((item, i) => (
        <span key={item.fqn} className="flex items-center gap-0.5">
          {i > 0 && <ChevronRight className="h-3 w-3 flex-shrink-0" />}
          <button
            className="hover:text-foreground hover:underline transition-colors truncate max-w-[120px]"
            onClick={() => onNavigate(item.fqn)}
            title={`${item.node_type}: ${item.fqn}`}
          >
            <span className="text-[10px] opacity-70 mr-0.5">
              {TYPE_ICONS[item.node_type] ?? item.node_type}
            </span>
            {item.name}
          </button>
        </span>
      ))}
    </nav>
  )
}
