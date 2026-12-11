import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import type { AuthorInfo } from '@/types/api'
import { User } from 'lucide-react'

function displayName(author: AuthorInfo): string {
  return author.name || author.email || author.id.slice(0, 8)
}

interface AuthorBadgesProps {
  authors: AuthorInfo[]
  maxDisplay?: number
}

export function AuthorBadges({ authors, maxDisplay = 3 }: AuthorBadgesProps) {
  if (!authors || authors.length === 0) return null

  const visible = authors.slice(0, maxDisplay)
  const overflow = authors.length - maxDisplay

  return (
    <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
      <User className="h-3 w-3 shrink-0" />
      {visible.map((author, i) => (
        <span key={author.id}>
          {author.email ? (
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="cursor-default hover:text-foreground transition-colors">
                  {displayName(author)}
                </span>
              </TooltipTrigger>
              <TooltipContent>
                <span className="text-xs">{author.email}</span>
              </TooltipContent>
            </Tooltip>
          ) : (
            <span>{displayName(author)}</span>
          )}
          {i < visible.length - 1 && ','}
        </span>
      ))}
      {overflow > 0 && (
        <Tooltip>
          <TooltipTrigger asChild>
            <span className="cursor-default hover:text-foreground transition-colors">
              +{overflow}
            </span>
          </TooltipTrigger>
          <TooltipContent>
            <div className="text-xs space-y-0.5">
              {authors.slice(maxDisplay).map((a) => (
                <div key={a.id}>
                  {displayName(a)}
                  {a.email && <span className="text-muted-foreground ml-1">({a.email})</span>}
                </div>
              ))}
            </div>
          </TooltipContent>
        </Tooltip>
      )}
    </span>
  )
}
