import { Layers } from 'lucide-react'
import { useNavigate } from 'react-router'
import { useUiExtension } from '@/app/extension'
import { DropdownMenuItem } from '@/components/ui/dropdown-menu'

/** The edition the open build is, as the account menu labels it. */
export const OPEN_EDITION_NAME = 'Community'

/**
 * The account menu's way to Settings → Editions, with the build's edition beside it. No grant hides
 * it — the page is static text.
 */
export function EditionsMenuItem() {
  const navigate = useNavigate()
  const edition = useUiExtension().editions?.name ?? OPEN_EDITION_NAME
  return (
    <DropdownMenuItem onClick={() => navigate('/settings/editions')}>
      <Layers className="h-4 w-4" />
      <span className="ml-2">Editions</span>
      <span className="ml-auto pl-3 text-[10px] uppercase tracking-[0.12em] text-muted-foreground/70">
        {edition}
      </span>
    </DropdownMenuItem>
  )
}
