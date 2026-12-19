/**
 * @not-routed: the auth gate in `app/App.tsx` renders this instead of the
 * router whenever nobody is signed in, so the app has no `/login` address to
 * link to or bookmark. Sign-in belongs at whatever URL the user arrived at.
 */
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Logo } from '@/components/common/Logo'
import { useAuth } from '../hooks/use-auth'
import { useLogin } from '../api/use-login'
import { LogIn } from 'lucide-react'

export function LoginPage() {
  const { setToken } = useAuth()
  const login = useLogin()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault()
    login.mutate(
      { email, password },
      {
        onSuccess: (data) => {
          setToken(data.access_token, data.user ? { name: data.user.name, email: data.user.email, role: data.user.role ?? 'user', draft_mode: data.user.draft_mode ?? false } : undefined)
        },
      },
    )
  }

  const canSubmit = email.trim() && password.trim() && !login.isPending

  return (
    // Outside the app frame the document never scrolls (body overflow: hidden), so the page is its
    // own scroller, as tall as what the phone shows; safe-center keeps the card's top reachable when
    // the keyboard leaves less room than the card needs.
    <div className="flex h-dvh items-center-safe justify-center overflow-y-auto bg-background px-4 pt-[max(1rem,env(safe-area-inset-top))] pb-[max(1rem,env(safe-area-inset-bottom))]">
      <Card className="w-full max-w-md">
        <CardHeader className="text-center">
          <div className="mb-4 flex justify-center">
            <Logo />
          </div>
          <CardTitle>Welcome to AI Council</CardTitle>
          <CardDescription>Sign in to continue</CardDescription>
        </CardHeader>
        <CardContent>
          <form onSubmit={handleSubmit} className="space-y-4">
            <div className="space-y-2">
              <Label htmlFor="email">Email</Label>
              <Input
                id="email"
                type="email"
                placeholder="you@example.com"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoFocus
                autoComplete="email"
              />
            </div>
            <div className="space-y-2">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                type="password"
                placeholder="Enter password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
              />
            </div>

            {login.isError && (
              <p role="alert" className="text-sm text-destructive">
                {(() => {
                  const err = login.error as { response?: { status?: number; data?: { detail?: unknown } }; code?: string }
                  const status = err?.response?.status
                  if (!err?.response || err.code === 'ERR_NETWORK') return 'Cannot reach the server. Please try again later.'
                  if (status === 502 || status === 503) return 'API is starting up. Please wait a moment and try again.'
                  const detail = err.response?.data?.detail
                  if (typeof detail === 'string') return detail
                  if (Array.isArray(detail)) return detail.map((e: { msg?: string }) => e.msg).join('; ')
                  return 'Invalid email or password'
                })()}
              </p>
            )}

            <Button type="submit" className="w-full" disabled={!canSubmit}>
              {login.isPending ? (
                'Signing in...'
              ) : (
                <>
                  <LogIn className="mr-2 h-4 w-4" />
                  Sign In
                </>
              )}
            </Button>
          </form>

          <p className="mt-4 text-center text-xs text-muted-foreground">
            Contact your administrator if you need an account.
          </p>
        </CardContent>
      </Card>
    </div>
  )
}
