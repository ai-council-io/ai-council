import * as React from 'react'
import * as ScrollAreaPrimitive from '@radix-ui/react-scroll-area'
import { cn } from '@/lib/utils'

const ScrollArea = React.forwardRef<
  React.ComponentRef<typeof ScrollAreaPrimitive.Root>,
  React.ComponentPropsWithoutRef<typeof ScrollAreaPrimitive.Root> & { viewportRef?: React.Ref<HTMLDivElement> }
>(({ className, children, viewportRef, ...props }, ref) => (
  <ScrollAreaPrimitive.Root ref={ref} className={cn('relative overflow-hidden', className)} {...props}>
    {/* ``max-h-[inherit]`` lets the viewport inherit a ``max-h-*`` set on the
        Root. Without it, a Root with ONLY a max-height (no definite height)
        leaves the viewport's ``h-full`` resolving to ``auto`` — the viewport
        grows to its full content height, never overflows, and never scrolls,
        while the Root's ``overflow-hidden`` silently clips the tail (e.g. the
        last rows of a long project/branch list). Inheriting the max-height
        turns the viewport into a real scroll container. For Roots with a
        definite (``h-*`` / ``flex-1``) height the inherited value is ``none``,
        so this is a no-op there.
        ``[&>div]:block!`` overrides the inner box Radix lays out as
        ``display: table`` — a shape for a horizontal scrollbar, which this
        component never draws. The table grew to its widest row, so every row
        of a list came out that wide, ``truncate`` never fired, and counts and
        tags at a row's right edge sat past the visible box. */}
    <ScrollAreaPrimitive.Viewport ref={viewportRef} className="h-full max-h-[inherit] w-full rounded-[inherit] [&>div]:block!">
      {children}
    </ScrollAreaPrimitive.Viewport>
    <ScrollBar />
    <ScrollAreaPrimitive.Corner />
  </ScrollAreaPrimitive.Root>
))
ScrollArea.displayName = ScrollAreaPrimitive.Root.displayName

const ScrollBar = React.forwardRef<
  React.ComponentRef<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>,
  React.ComponentPropsWithoutRef<typeof ScrollAreaPrimitive.ScrollAreaScrollbar>
>(({ className, orientation = 'vertical', ...props }, ref) => (
  <ScrollAreaPrimitive.ScrollAreaScrollbar
    ref={ref}
    orientation={orientation}
    className={cn(
      'flex touch-none select-none transition-colors',
      orientation === 'vertical' && 'h-full w-2.5 border-l border-l-transparent p-[1px]',
      orientation === 'horizontal' && 'h-2.5 flex-col border-t border-t-transparent p-[1px]',
      className,
    )}
    {...props}
  >
    <ScrollAreaPrimitive.ScrollAreaThumb className="relative flex-1 rounded-full bg-border" />
  </ScrollAreaPrimitive.ScrollAreaScrollbar>
))
ScrollBar.displayName = ScrollAreaPrimitive.ScrollAreaScrollbar.displayName

export { ScrollArea, ScrollBar }
