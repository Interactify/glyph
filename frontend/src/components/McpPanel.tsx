import { useEffect, useState } from 'react'
import { useMcp } from '../store/mcp'
import { api, mcpServerToConfig, type McpServer, type McpServerConfig, type McpTransport, type McpTool } from '../lib/api'
import { Button, Card, Field, INPUT, Input, PanelHeader, Pill, SectionHeader } from './ui'
import { RowMenu } from './RowMenu'
import { EmptyState } from './EmptyState'
import { Icon } from './Icon'
import { confirmAction } from '../store/confirm'
import { useToasts } from '../store/toasts'

// Health dot color per live state — uses semantic tokens, never inline hex.
const STATE_META: Record<McpServer['state'], { color: string; label: string }> = {
  connected: { color: 'var(--success)', label: 'Connected' },
  error: { color: 'var(--danger)', label: 'Error' },
  disabled: { color: 'var(--faint)', label: 'Disabled' },
}

function HealthDot({ state }: { state: McpServer['state'] }) {
  const m = STATE_META[state]
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-[var(--muted)]" title={m.label}>
      <span className={`h-2 w-2 ${state === 'connected' ? 'g-pulse' : ''}`} style={{ backgroundColor: m.color, ['--g-pulse-color' as string]: m.color }} />
      {m.label}
    </span>
  )
}

function ServerRow({ s }: { s: McpServer }) {
  const { update, remove, reconnect, togglePin } = useMcp()
  const [expanded, setExpanded] = useState(false)
  const [editing, setEditing] = useState(false)
  const [tools, setTools] = useState<McpTool[] | null>(null)
  const [loadingTools, setLoadingTools] = useState(false)

  const toConfig = () => mcpServerToConfig(s)

  const toggleTools = async () => {
    const next = !expanded
    setExpanded(next)
    if (next && tools === null) {
      setLoadingTools(true)
      try {
        setTools(await api.getMcpServerTools(s.name))
      } catch {
        setTools([])
      } finally {
        setLoadingTools(false)
      }
    }
  }

  const onDelete = async () => {
    if (
      await confirmAction({
        title: `Remove "${s.name}"?`,
        body: 'The server config and its tools will be removed from Glyph.',
        confirmLabel: 'Remove',
        danger: true,
      })
    ) {
      await remove(s.name)
    }
  }

  const push = useToasts((t) => t.push)
  const onConnect = async () => {
    const res = await api.connectMcpOAuth(s.name)
    if (res.auth_url) {
      window.open(res.auth_url, '_blank', 'noopener')
      push('Opened the authorization page — approve access there, then return here.', 'info')
    } else {
      push(res.error || 'Could not start the OAuth flow.', 'error')
    }
  }

  const pinned = s.pinned ?? []

  return (
    <Card tone={s.state === 'error' ? 'danger' : 'default'} className="p-3">
      <div className="flex items-center gap-3 flex-wrap">
        <span className="font-medium text-sm text-[var(--text)]">{s.name}</span>
        <Pill>{s.transport}</Pill>
        {s.provisioned && (
          <Pill title="Glyph derives this server from the project's own files on every startup">
            Provisioned
          </Pill>
        )}
        <HealthDot state={s.state} />
        <span className="text-xs text-[var(--faint)]">{s.tools} tool{s.tools === 1 ? '' : 's'}</span>
        {/* Which folder a provisioned Godot server is bound to: a project can hold its game one
            folder down, or two games, and the name alone does not say which is which. */}
        {s.provisioned && s.cwd && (
          <span className="text-xs text-[var(--faint)] truncate max-w-[40ch]" title={s.cwd}>
            {s.cwd.split('/').filter(Boolean).slice(-2).join('/')}
          </span>
        )}
        <div className="ml-auto flex items-center gap-1.5">
          {s.auth?.type === 'oauth' && (
            <Button variant="primary" onClick={onConnect} title="Authorize this server with OAuth">
              <Icon name="shield" size={13} /> Connect
            </Button>
          )}
          <Pill
            active={s.trusted}
            onClick={() => update(s.name, { ...toConfig(), trusted: !s.trusted })}
            title={s.trusted ? 'Trusted — click to require approval' : 'Untrusted — click to trust'}
          >
            <Icon name="shield" size={12} /> {s.trusted ? 'Trusted' : 'Untrusted'}
          </Pill>
          <Button variant="ghost" onClick={toggleTools}>
            <Icon name={expanded ? 'list' : 'list'} size={13} /> {expanded ? 'Hide tools' : 'View tools'}
          </Button>
          {/* Reconnect, edit and remove are the row's housekeeping: its menu (redesign A2 Task 5).
              A provisioned server is derived from the project on every reload, so only its trust and
              pins are ours to change — both already on this row — and its menu offers no edit or
              remove. */}
          <RowMenu label="Server actions" actions={[
            { key: 'reconnect', label: 'Reconnect', icon: 'refresh', onSelect: () => { void reconnect(s.name) } },
            ...(!s.provisioned ? [
              { key: 'edit', label: 'Edit server', icon: 'edit' as const, onSelect: () => setEditing((v) => !v) },
              { key: 'remove', label: 'Remove server', icon: 'delete' as const, danger: true, onSelect: () => { void onDelete() } },
            ] : []),
          ]} />
        </div>
      </div>

      {s.error && (
        <div className="mt-2 text-xs text-[var(--danger)] break-words">{s.error}</div>
      )}

      {editing && <ServerForm initial={s} onDone={() => setEditing(false)} />}

      {expanded && (
        <div className="mt-3 border-t border-[var(--border-soft)] pt-3 space-y-1">
          {loadingTools && <div className="text-xs text-[var(--faint)]">Loading tools…</div>}
          {!loadingTools && tools && tools.length === 0 && (
            <div className="text-xs text-[var(--faint)]">No tools exposed by this server.</div>
          )}
          {!loadingTools &&
            tools?.map((t) => {
              const isPinned = pinned.includes(t.name)
              return (
                <div key={t.name} className="g-row flex items-start gap-2 text-xs">
                  <button
                    className={`g-press shrink-0 ${isPinned ? 'text-[var(--warn)]' : 'text-[var(--faint)] hover:text-[var(--muted)]'}`}
                    title={isPinned ? 'Unpin tool' : 'Pin tool'}
                    aria-label={isPinned ? 'Unpin tool' : 'Pin tool'}
                    onClick={() => togglePin(s.name, t.name)}
                  >
                    <Icon name="pin" size={13} />
                  </button>
                  <span className="font-mono text-[var(--text)]">{t.name}</span>
                  {t.group && (
                    <span className="shrink-0 border border-[var(--border)] px-1 text-[10px] text-[var(--muted)]" title="Toolset">
                      {t.group}
                    </span>
                  )}
                  {t.description && <span className="text-[var(--faint)] flex-1">{t.description}</span>}
                </div>
              )
            })}
        </div>
      )}
    </Card>
  )
}

type AuthType = 'none' | 'bearer' | 'oauth'

const argsToText = (args?: string[]) => (args ?? []).join(' ')
const envToText = (env?: Record<string, string>) =>
  Object.entries(env ?? {}).map(([k, v]) => `${k}=${v}`).join(', ')

// One form for adding a server and for editing one. Editing starts from the saved config and sends
// all of it back, so a field this form does not show (pinned tools, project, cwd) survives a save.
function ServerForm({ initial, onDone }: { initial?: McpServer; onDone?: () => void }) {
  const add = useMcp((s) => s.add)
  const update = useMcp((s) => s.update)
  const push = useToasts((s) => s.push)
  const editing = !!initial
  const [name, setName] = useState(initial?.name ?? '')
  const [transport, setTransport] = useState<McpTransport>(initial?.transport ?? 'stdio')
  const [command, setCommand] = useState(initial?.command ?? '')
  const [url, setUrl] = useState(initial?.url ?? '')
  const [trusted, setTrusted] = useState(initial?.trusted ?? false)
  const [argsText, setArgsText] = useState(argsToText(initial?.args))
  const [envText, setEnvText] = useState(envToText(initial?.env))
  const initialAuth = (initial?.auth?.type as AuthType | undefined) ?? 'none'
  const [authType, setAuthType] = useState<AuthType>(initialAuth)
  const [token, setToken] = useState('')
  const [scope, setScope] = useState(initial?.auth?.scope ?? '')
  // Blank = the manager's own default. Kept as text so a cleared field reads as "default", not 0.
  const [connectText, setConnectText] = useState(initial?.connect_timeout != null ? String(initial.connect_timeout) : '')
  const [callText, setCallText] = useState(initial?.call_timeout != null ? String(initial.call_timeout) : '')
  // Only a token stored for THIS server under bearer auth can be kept by leaving the field empty.
  const tokenOnFile = editing && initialAuth === 'bearer' && !!initial?.has_token

  const submit = async () => {
    const n = name.trim()
    if (!n) {
      push('Server name is required', 'error')
      return
    }
    const isStdio = transport === 'stdio'
    if (isStdio && !command.trim()) {
      push('A command is required for stdio servers', 'error')
      return
    }
    if (!isStdio && !url.trim()) {
      push('A URL is required for http/sse servers', 'error')
      return
    }
    if (!isStdio && authType === 'bearer' && !token.trim() && !tokenOnFile) {
      push('A token is required for bearer auth', 'error')
      return
    }
    const seconds = (text: string) => (text.trim() === '' ? null : Number(text))
    const connectTimeout = seconds(connectText)
    const callTimeout = seconds(callText)
    if ([connectTimeout, callTimeout].some((t) => t !== null && !(t > 0))) {
      push('A timeout is a number of seconds greater than 0 — or blank for the default', 'error')
      return
    }
    // args: whitespace-separated. env: comma-separated KEY=value pairs, split on the FIRST
    // '=' only so a value containing '=' survives. An entry with no '=' at all is dropped
    // (not defaulted to "" — a bare typo like "FOO" must not silently become {"FOO": ""}, nor
    // corrupt into some other key), the same way an entry with an empty key is dropped.
    // Untouched on an edit, the saved values go back as they are: an argument containing a space,
    // or an env value containing a comma, does not survive the round trip through this text.
    const args = editing && argsText === argsToText(initial.args) ? (initial.args ?? [])
      : argsText.trim() ? argsText.trim().split(/\s+/) : []
    const env = editing && envText === envToText(initial.env) ? (initial.env ?? {}) : Object.fromEntries(
      envText.split(',').map((p) => p.trim()).filter(Boolean)
        .filter((p) => p.includes('='))
        .map((p) => { const i = p.indexOf('='); return [p.slice(0, i), p.slice(i + 1)] })
        .filter(([k]) => k))
    // Auth only means something for a remote transport. Keep whatever else the saved auth carried
    // (a bearer server's token_ref) while its type is unchanged.
    const kept = authType === initialAuth ? (initial?.auth ?? {}) : {}
    let auth: McpServerConfig['auth'] = initial?.auth ?? { type: 'none' }
    if (!isStdio && authType === 'none') auth = { type: 'none' }
    if (!isStdio && authType === 'bearer') auth = { ...kept, type: 'bearer' }
    if (!isStdio && authType === 'oauth') {
      const { scope: _old, ...rest } = kept
      auth = { ...rest, type: 'oauth', ...(scope.trim() ? { scope: scope.trim() } : {}) }
    }
    const cfg: McpServerConfig = {
      ...(initial ? mcpServerToConfig(initial) : { enabled: true }),
      name: n,
      transport,
      command: isStdio ? command.trim() : null,
      args,
      env,
      url: isStdio ? null : url.trim(),
      trusted,
      connect_timeout: connectTimeout,
      call_timeout: callTimeout,
      auth,
      ...(!isStdio && authType === 'bearer' && token.trim() ? { bearer_token: token.trim() } : {}),
    }
    try {
      if (editing) {
        await update(initial.name, cfg)
        push(`Saved "${n}"`, 'success')
        onDone?.()
        return
      }
      await add(cfg)
      push(`Added "${n}"`, 'success')
      setName('')
      setCommand('')
      setUrl('')
      setTrusted(false)
      setArgsText('')
      setEnvText('')
      setAuthType('none')
      setToken('')
      setScope('')
      setConnectText('')
      setCallText('')
    } catch {
      push(editing ? 'Could not save server' : 'Could not add server', 'error')
    }
  }

  const selectCls = `${INPUT} w-full px-2 py-1 text-xs`

  const body = (
    <>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
        <Field label="Name">
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="my-server"
            disabled={editing} title={editing ? 'Remove and add the server again to rename it' : undefined} />
        </Field>
        <Field label="Transport">
          <select className={selectCls} value={transport} onChange={(e) => setTransport(e.target.value as McpTransport)}>
            <option value="stdio">stdio</option>
            <option value="http">http</option>
            <option value="sse">sse</option>
          </select>
        </Field>
        {transport === 'stdio' ? (
          <Field label="Command">
            <Input value={command} onChange={(e) => setCommand(e.target.value)} placeholder="npx -y @scope/server" />
          </Field>
        ) : (
          <Field label="URL">
            <Input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://host/mcp" />
          </Field>
        )}
        {transport === 'stdio' && (
          <>
            <Field label="Args">
              <Input value={argsText} onChange={(e) => setArgsText(e.target.value)} placeholder="--project-path /abs/path" />
            </Field>
            <Field label="Env">
              <Input value={envText} onChange={(e) => setEnvText(e.target.value)} placeholder="KEY=value, KEY2=value2" />
            </Field>
          </>
        )}
        <Field label="Connect timeout (s)">
          <Input type="number" min={1} value={connectText} onChange={(e) => setConnectText(e.target.value)}
            placeholder="20 (default)" />
        </Field>
        <Field label="Call timeout (s)" hint="How long one tool call may take before it is given up on">
          <Input type="number" min={1} value={callText} onChange={(e) => setCallText(e.target.value)}
            placeholder="60 (default)" />
        </Field>
        {transport !== 'stdio' && (
          <>
            <Field label="Auth">
              <select className={selectCls} value={authType} onChange={(e) => setAuthType(e.target.value as AuthType)}>
                <option value="none">None</option>
                <option value="bearer">Bearer token</option>
                <option value="oauth">OAuth</option>
              </select>
            </Field>
            {authType === 'bearer' && (
              <Field label="Token" hint="Kept in Glyph's secret store — never shown again, never in the saved config">
                <Input type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)}
                  placeholder={tokenOnFile ? 'Stored — leave empty to keep' : 'Paste the token'} />
              </Field>
            )}
            {authType === 'oauth' && (
              <Field label="Scope" hint="Save, then press Connect on the server to authorize it">
                <Input value={scope} onChange={(e) => setScope(e.target.value)} placeholder="Scope (optional)" />
              </Field>
            )}
          </>
        )}
      </div>
      <div className="flex items-center justify-between">
        <label className="flex items-center gap-2 text-xs text-[var(--muted)]">
          <input type="checkbox" checked={trusted} onChange={(e) => setTrusted(e.target.checked)} />
          Trusted (skip per-call approval)
        </label>
        {editing ? (
          <div className="flex items-center gap-1.5">
            <Button variant="ghost" onClick={onDone}>Cancel</Button>
            <Button onClick={submit}>Save</Button>
          </div>
        ) : (
          <Button onClick={submit}>
            <Icon name="plus" size={13} /> Add
          </Button>
        )}
      </div>
    </>
  )

  if (editing) {
    return (
      <div role="form" aria-label={`Edit ${initial.name}`} className="mt-3 border-t border-[var(--border-soft)] pt-3 space-y-3">
        {body}
      </div>
    )
  }
  return (
    <Card className="p-3 space-y-3">
      <SectionHeader>Add server</SectionHeader>
      {body}
    </Card>
  )
}

function ImportForm() {
  const importJson = useMcp((s) => s.importJson)
  const push = useToasts((s) => s.push)
  const [text, setText] = useState('')

  const submit = async () => {
    if (!text.trim()) {
      push('Paste an mcp.json object first', 'error')
      return
    }
    let parsed: unknown
    try {
      parsed = JSON.parse(text)
    } catch {
      push('Invalid JSON — could not parse', 'error')
      return
    }
    try {
      const imported = await importJson(parsed)
      push(
        imported.length ? `Imported ${imported.length}: ${imported.join(', ')}` : 'No servers found to import',
        imported.length ? 'success' : 'info',
      )
      if (imported.length) setText('')
    } catch {
      push('Import failed', 'error')
    }
  }

  return (
    <Card className="p-3 space-y-2">
      <SectionHeader>Import mcp.json</SectionHeader>
      <textarea
        className={`${INPUT} w-full h-28 px-2 py-1 text-xs`}
        placeholder={'{ "mcpServers": { "fs": { "command": "npx", "args": ["-y", "server-fs"] } } }'}
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className="flex justify-end">
        <Button variant="subtle" onClick={submit}>
          <Icon name="export" size={13} /> Import
        </Button>
      </div>
    </Card>
  )
}

export function McpPanel() {
  const { servers, load } = useMcp()

  useEffect(() => {
    load()
  }, [load])

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Integrations — MCP servers that add external tools to the agent" />

      <div className="p-4 space-y-4 max-w-3xl w-full">
        <ServerForm />
        <ImportForm />

        <div className="space-y-2">
          <SectionHeader>Servers</SectionHeader>
          {servers.length === 0 ? (
            <EmptyState
              title="No MCP servers"
              hint="Add a server above, or paste a Claude-Desktop mcp.json to import one. Each server exposes its tools to the agent."
            />
          ) : (
            servers.map((s) => <ServerRow key={s.name} s={s} />)
          )}
        </div>
      </div>
    </main>
  )
}
