import { useEffect, useState } from 'react'
import { useVars } from '../store/vars'
import { RowMenu } from './RowMenu'
import { Button, CARD, INPUT, PanelHeader, ROW } from './ui'
import { EmptyState } from './EmptyState'

export function VariablesPanel({ projectId, embedded = false }: { projectId: string | null; embedded?: boolean }) {
  const { vars, load, add, remove } = useVars()
  const [key, setKey] = useState('')
  const [value, setValue] = useState('')
  const [secret, setSecret] = useState(true)

  useEffect(() => {
    if (projectId) load(projectId)
  }, [projectId, load])

  const submit = async () => {
    if (!key.trim()) return
    await add(key, value, secret)
    setKey('')
    setValue('')
  }

  const input = `${INPUT} px-2 py-1`

  const body = (
    <div className={embedded ? 'max-w-2xl space-y-4 text-sm' : 'p-4 max-w-2xl space-y-4 text-sm'}>
        <p className="text-xs text-[var(--faint)]">
          Stored per project and injected into the agent's shell as environment variables (use
          <code className="mx-1 text-[var(--accent-2)]">$NAME</code>). Secrets are never shown in
          the conversation or logs.
        </p>

        <div className={`${CARD} flex gap-2 items-center p-2`}>
          <input
            className={`w-40 ${input}`}
            placeholder="KEY (e.g. GITHUB_TOKEN)"
            value={key}
            onChange={(e) => setKey(e.target.value)}
          />
          <input
            className={`flex-1 ${input}`}
            placeholder="value"
            type={secret ? 'password' : 'text'}
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && submit()}
          />
          <label className="text-xs text-[var(--muted)] flex items-center gap-1">
            <input type="checkbox" checked={secret} onChange={(e) => setSecret(e.target.checked)} />
            secret
          </label>
          <Button onClick={submit}>Add</Button>
        </div>

        {vars.length === 0 && (
        <EmptyState title="No variables yet"
          hint="Store project secrets and settings here — the employee can use $NAME without ever seeing the value in chat." />
      )}
        <ul className="space-y-1">
          {vars.map((v) => (
            <li key={v.key} data-var-row={v.key} className={`${ROW} flex items-center gap-2 px-2 py-1.5 text-xs`}>
              <span className="text-[var(--accent-2)]">{v.key}</span>
              <span className="text-[var(--faint)]">=</span>
              <span className="flex-1 text-[var(--muted)]">{v.secret ? '•••••• (secret)' : v.value}</span>
              {/* Delete is housekeeping: the row's menu (redesign A2 Task 5). */}
              <RowMenu label="Variable actions" actions={[
                { key: 'delete', label: 'Delete', icon: 'delete', danger: true, onSelect: () => remove(v.key) },
              ]} />
            </li>
          ))}
        </ul>
    </div>
  )

  if (embedded) return body
  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Variables &amp; secrets — per project" />
      {body}
    </main>
  )
}
