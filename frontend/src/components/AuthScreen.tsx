import { useState } from 'react'
import type { FormEvent } from 'react'
import { api, describeApiError, type AuthUser } from '../services/api'
import { AlertIcon, VaultIcon } from './icons'
import { Spinner } from './Spinner'

type AuthMode = 'login' | 'register'

interface AuthScreenProps {
  onAuthenticated: (user: AuthUser) => void
}

const INPUT_CLASS = 'field'
const LABEL_CLASS = 'block text-xs font-semibold tracking-wide text-muted uppercase'

export function AuthScreen({ onAuthenticated }: AuthScreenProps) {
  const [mode, setMode] = useState<AuthMode>('login')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [passwordConfirm, setPasswordConfirm] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const isRegister = mode === 'register'

  function switchMode(next: AuthMode) {
    setMode(next)
    setError(null)
    setPasswordConfirm('')
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (submitting) {
      return
    }

    if (isRegister && password !== passwordConfirm) {
      setError('Passwords do not match.')
      return
    }

    setSubmitting(true)
    setError(null)
    try {
      const user = isRegister
        ? await api.register({
            email,
            password,
            password_confirm: passwordConfirm,
          })
        : await api.login({ email, password })
      onAuthenticated(user)
    } catch (caught) {
      setError(describeApiError(caught, 'Sign-in could not be completed.'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-canvas px-4 py-10 text-ink">
      <div className="w-full max-w-md">
        <div className="flex flex-col items-center text-center">
          <div className="flex h-14 w-14 items-center justify-center rounded-2xl border border-accent/25 bg-accent-wash text-accent shadow-lg shadow-black/30">
            <VaultIcon className="h-7 w-7" />
          </div>
          <h1 className="mt-5 text-2xl font-semibold tracking-tight">MindVault</h1>
          <p className="mt-1.5 text-sm leading-6 text-muted">
            {isRegister
              ? 'Create an account to start your private knowledge vault.'
              : 'Sign in to open your private knowledge vault.'}
          </p>
        </div>

        <div className="surface mt-7 p-6 sm:p-7">
          <div className="grid grid-cols-2 gap-1 rounded-lg border border-line bg-sunken p-1">
            <button
              type="button"
              onClick={() => switchMode('login')}
              aria-pressed={!isRegister}
              className={`rounded-md px-3 py-2 text-sm font-medium transition ${
                !isRegister ? 'bg-accent-wash text-ink' : 'text-muted hover:text-ink'
              }`}
            >
              Sign in
            </button>
            <button
              type="button"
              onClick={() => switchMode('register')}
              aria-pressed={isRegister}
              className={`rounded-md px-3 py-2 text-sm font-medium transition ${
                isRegister ? 'bg-accent-wash text-ink' : 'text-muted hover:text-ink'
              }`}
            >
              Create account
            </button>
          </div>

          <form className="mt-6 space-y-4" onSubmit={handleSubmit} noValidate>
            <div>
              <label htmlFor="auth-email" className={LABEL_CLASS}>
                Email
              </label>
              <input
                id="auth-email"
                type="email"
                name="email"
                autoComplete="email"
                required
                value={email}
                onChange={(event) => setEmail(event.target.value)}
                className={`${INPUT_CLASS} mt-2`}
                placeholder="you@example.com"
                disabled={submitting}
              />
            </div>

            <div>
              <label htmlFor="auth-password" className={LABEL_CLASS}>
                Password
              </label>
              <input
                id="auth-password"
                type="password"
                name="password"
                autoComplete={isRegister ? 'new-password' : 'current-password'}
                required
                minLength={isRegister ? 8 : undefined}
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                className={`${INPUT_CLASS} mt-2`}
                placeholder={isRegister ? 'At least 8 characters' : 'Your password'}
                disabled={submitting}
              />
            </div>

            {isRegister && (
              <div>
                <label htmlFor="auth-password-confirm" className={LABEL_CLASS}>
                  Confirm password
                </label>
                <input
                  id="auth-password-confirm"
                  type="password"
                  name="password-confirm"
                  autoComplete="new-password"
                  required
                  minLength={8}
                  value={passwordConfirm}
                  onChange={(event) => setPasswordConfirm(event.target.value)}
                  className={`${INPUT_CLASS} mt-2`}
                  placeholder="Repeat your password"
                  disabled={submitting}
                />
              </div>
            )}

            {error && (
              <div
                role="alert"
                className="flex items-start gap-2 rounded-lg border border-bad/30 bg-bad/10 px-3 py-2.5 text-xs leading-5 text-bad"
              >
                <AlertIcon className="mt-0.5 h-4 w-4 shrink-0" />
                <span>{error}</span>
              </div>
            )}

            <button type="submit" className="btn btn-primary w-full" disabled={submitting}>
              {submitting && <Spinner />}
              {isRegister ? 'Create account' : 'Sign in'}
            </button>
          </form>

          <p className="mt-5 text-center text-[11px] leading-5 text-faint">
            Sessions are stored server-side in an HttpOnly cookie. Your notes stay scoped to your
            account.
          </p>
        </div>
      </div>
    </div>
  )
}
