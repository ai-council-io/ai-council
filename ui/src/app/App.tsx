import { lazy, Suspense, type ReactNode } from 'react'
import { RouterProvider, type createBrowserRouter } from 'react-router'
import { Providers } from './providers'
import { UiExtensionProvider, type UiExtension } from './extension'
import { useAuth, LoginPage } from '@/features/auth'
import { useTokenRefresh } from '@/features/auth/hooks/use-token-refresh'
import { PageLoader } from '@/components/common/LoadingSpinner'

type AppRouter = ReturnType<typeof createBrowserRouter>

function NoGate({ children }: Readonly<{ children: ReactNode }>) {
  return children
}

// Lazy like every routed page. Imported statically, this one page outside the router put
// the whole chat and markdown stack into the entry bundle that every visit downloads
// (ADR-122).
const SharedConversationPage = lazy(() =>
  import('@/features/chat/components/SharedConversationPage').then((m) => ({
    default: m.SharedConversationPage,
  })),
)

function AppContent({ router }: Readonly<{ router: AppRouter }>) {
  const { isAuthenticated } = useAuth()
  useTokenRefresh()

  // Public read-only share view (migration 025) — must render OUTSIDE the
  // login gate so anonymous visitors can open a shared link. The page itself
  // reads auth state to decide whether to offer "Import a copy".
  if (window.location.pathname.startsWith('/shared/')) {
    return (
      <Suspense
        fallback={
          <div className="h-dvh">
            <PageLoader />
          </div>
        }
      >
        <SharedConversationPage />
      </Suspense>
    )
  }

  if (!isAuthenticated) {
    return <LoginPage />
  }

  return <RouterProvider router={router} />
}

/** The app shell: the extension's gate first, then the shared-link view, sign-in, the router. */
export default function App({ extension, router }: Readonly<{ extension: UiExtension; router: AppRouter }>) {
  const Gate = extension.Gate ?? NoGate
  return (
    <Providers>
      <UiExtensionProvider value={extension}>
        <Gate>
          <AppContent router={router} />
        </Gate>
      </UiExtensionProvider>
    </Providers>
  )
}
