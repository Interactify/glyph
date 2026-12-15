import { useState } from 'react'
import { useAuth } from '../store/auth'
import { useToasts } from '../store/toasts'
import { Card } from './ui/Card'
import { Field, Input } from './ui/Field'
import { Button, PixelGlyph } from './ui'

export function LoginPage() {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [loading, setLoading] = useState(false)
  const login = useAuth((s) => s.login)
  const push = useToasts((s) => s.push)

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!username || !password) return
    setLoading(true)
    try {
      const ok = await login(username, password)
      if (!ok) {
        push('Incorrect username or password', 'error')
      }
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="flex h-full w-full items-center justify-center bg-[var(--bg)]">
      <Card className="g-glitch-in w-80 p-6">
        <h1 className="mb-5 flex items-center gap-2 text-[15px] font-bold text-[var(--text)]"><PixelGlyph /> Sign in to Glyph</h1>
        <form onSubmit={handleSubmit} className="flex flex-col gap-4">
          <Field label="Username">
            <Input
              type="text"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="Username"
              autoFocus
              autoComplete="username"
            />
          </Field>
          <Field label="Password">
            <Input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Password"
              autoComplete="current-password"
            />
          </Field>
          <Button type="submit" disabled={loading || !username || !password}>
            {loading ? 'Signing in…' : 'Sign in'}
          </Button>
        </form>
      </Card>
    </div>
  )
}
