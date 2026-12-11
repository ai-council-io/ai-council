import { Suspense, type ReactNode } from 'react'
import { PageLoader } from '@/components/common/LoadingSpinner'

/**
 * Suspense boundary every lazy route element is wrapped in.
 *
 * Lives outside `router.tsx` because that module's export is the router itself,
 * not a component: keeping a component there costs Fast Refresh on every route
 * edit (the whole router module remounts instead of hot-swapping).
 */
export function SuspenseWrapper({ children }: Readonly<{ children: ReactNode }>) {
  return <Suspense fallback={<PageLoader />}>{children}</Suspense>
}
