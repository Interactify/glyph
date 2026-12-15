// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import type { McpServer } from '../lib/api'

const SERVER: McpServer = {
  name: 'fs',
  transport: 'stdio',
  command: 'npx',
  args: [],
  env: {},
  url: null,
  auth: null,
  trusted: true,
  pinned: [],
  enabled: true,
  state: 'connected',
  tools: 2,
  error: null,
}

const store = {
  servers: [SERVER] as McpServer[],
  load: vi.fn(),
  add: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  importJson: vi.fn(),
  reconnect: vi.fn(),
  togglePin: vi.fn(),
}

// useMcp(selector) and useMcp() both return the store object.
vi.mock('../store/mcp', () => ({
  useMcp: (sel?: (s: typeof store) => unknown) => (sel ? sel(store) : store),
}))

const confirmAction = vi.fn(async () => true)
vi.mock('../store/confirm', () => ({ confirmAction: (...a: unknown[]) => confirmAction(...(a as [])) }))
vi.mock('../store/toasts', () => ({ useToasts: (sel?: (s: { push: typeof vi.fn }) => unknown) => {
  const s = { push: vi.fn() }
  return sel ? sel(s) : s
} }))
// The real mcpServerToConfig: the edit form builds its save from it, and a stand-in would hide
// exactly the dropped-field bug that function exists to prevent.
vi.mock('../lib/api', async (importOriginal) => ({
  mcpServerToConfig: (await importOriginal<typeof import('../lib/api')>()).mcpServerToConfig,
  api: {
    getMcpServerTools: vi.fn(async () => [{ server: 'fs', name: 'read', description: 'Read a file', input_schema: {} }]),
    connectMcpOAuth: vi.fn(async () => ({ ok: true, auth_url: 'https://auth.example/authorize?state=abc' })),
  },
}))

import { McpPanel } from './McpPanel'
import { api } from '../lib/api'

beforeEach(() => {
  vi.clearAllMocks()
  store.servers = [SERVER]
})


// Redesign A2 Task 5: Reconnect, Edit and Remove moved off the server row into its RowMenu.
function openServerMenu() {
  fireEvent.click(screen.getByRole('button', { name: 'Server actions' }))
}
function fromServerMenu(item: string) {
  openServerMenu()
  fireEvent.click(screen.getByRole('menuitem', { name: item }))
}

describe('McpPanel', () => {
  it('renders a server row with its name, transport and state', () => {
    render(<McpPanel />)
    expect(screen.getByText('fs')).toBeTruthy()
    // "stdio" also appears as a <select> option in the add form, so just assert it's present.
    expect(screen.getAllByText('stdio').length).toBeGreaterThan(0)
    expect(screen.getByText('Connected')).toBeTruthy()
  })

  it('a provisioned Godot server shows which folder it is bound to', () => {
    store.servers = [{ ...SERVER, name: 'fennara:ab12cd34:game', provisioned: true,
                       cwd: '/Users/alice/web/myproject/game' }]
    render(<McpPanel />)
    expect(screen.getByText('myproject/game')).toBeTruthy()
  })

  it('MCP › Server actions › reconnect', () => {
    // clicking reconnect calls the store
    render(<McpPanel />)
    fromServerMenu('Reconnect')
    expect(store.reconnect).toHaveBeenCalledWith('fs')
  })

  it('MCP › Server actions › remove', async () => {
    // clicking delete confirms then calls remove
    render(<McpPanel />)
    fromServerMenu('Remove server')
    await waitFor(() => expect(store.remove).toHaveBeenCalledWith('fs'))
  })

  it('expanding tools loads them and pin calls togglePin', async () => {
    render(<McpPanel />)
    fireEvent.click(screen.getByText('View tools'))
    await waitFor(() => expect(api.getMcpServerTools).toHaveBeenCalledWith('fs'))
    const pinBtn = await screen.findByLabelText('Pin tool')
    fireEvent.click(pinBtn)
    expect(store.togglePin).toHaveBeenCalledWith('fs', 'read')
  })

  it('shows an empty state when there are no servers', () => {
    store.servers = []
    render(<McpPanel />)
    expect(screen.getByText(/No MCP servers/i)).toBeTruthy()
  })

  it('an oauth server shows a Connect button that starts the flow and opens the auth url', async () => {
    store.servers = [{ ...SERVER, name: 'gh', transport: 'http', url: 'https://x/mcp',
                       auth: { type: 'oauth' }, state: 'error' }]
    const open = vi.fn()
    vi.stubGlobal('open', open)
    render(<McpPanel />)
    fireEvent.click(screen.getByTitle(/Authorize/i))
    await waitFor(() => expect(api.connectMcpOAuth).toHaveBeenCalledWith('gh'))
    await waitFor(() => expect(open).toHaveBeenCalledWith('https://auth.example/authorize?state=abc', '_blank', 'noopener'))
    vi.unstubAllGlobals()
  })

  it('sends args and env from the add form', async () => {
    render(<McpPanel />)
    fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'fennara:game' } })
    fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'fennara-mcp' } })
    fireEvent.change(screen.getByPlaceholderText('--project-path /abs/path'), {
      target: { value: '--project-path /abs/path' },
    })
    fireEvent.click(screen.getByText('Add'))
    await waitFor(() => expect(store.add).toHaveBeenCalled())
    expect(store.add.mock.calls[0][0].args).toEqual(['--project-path', '/abs/path'])
  })

  it('env: keeps a value that itself contains "=" (splits on the first "=" only)', async () => {
    render(<McpPanel />)
    fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('KEY=value, KEY2=value2'), { target: { value: 'TOKEN=a=b' } })
    fireEvent.click(screen.getByText('Add'))
    await waitFor(() => expect(store.add).toHaveBeenCalled())
    expect(store.add.mock.calls[0][0].env).toEqual({ TOKEN: 'a=b' })
  })

  it('env: drops an entry with an empty key', async () => {
    render(<McpPanel />)
    fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('KEY=value, KEY2=value2'), { target: { value: '=orphan' } })
    fireEvent.click(screen.getByText('Add'))
    await waitFor(() => expect(store.add).toHaveBeenCalled())
    expect(store.add.mock.calls[0][0].env).toEqual({})
  })

  it('env: drops an entry with no "=" at all, instead of corrupting it into a key/value pair', async () => {
    render(<McpPanel />)
    fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('KEY=value, KEY2=value2'), { target: { value: 'FOO' } })
    fireEvent.click(screen.getByText('Add'))
    await waitFor(() => expect(store.add).toHaveBeenCalled())
    expect(store.add.mock.calls[0][0].env).toEqual({})
  })

  it('args: whitespace-only text yields no args, not [""]', async () => {
    render(<McpPanel />)
    fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'x' } })
    fireEvent.change(screen.getByPlaceholderText('--project-path /abs/path'), { target: { value: '  ' } })
    fireEvent.click(screen.getByText('Add'))
    await waitFor(() => expect(store.add).toHaveBeenCalled())
    expect(store.add.mock.calls[0][0].args).toEqual([])
  })

  // McpManager sends a bearer token from the secret store and runs the OAuth flow, but nothing in
  // the panel could set `auth` — so a remote server needing a token was added unauthenticated and
  // the Connect button, rendered only for oauth servers, could never appear.
  describe('auth', () => {
    function fillRemote(name: string) {
      fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: name } })
      fireEvent.change(screen.getByRole('combobox', { name: /^transport/i }), { target: { value: 'http' } })
      fireEvent.change(screen.getByPlaceholderText('https://host/mcp'), { target: { value: 'https://mcp.example/mcp' } })
    }

    it('adds a remote server with a bearer token', async () => {
      render(<McpPanel />)
      fillRemote('remote')
      fireEvent.change(screen.getByRole('combobox', { name: /^auth/i }), { target: { value: 'bearer' } })
      fireEvent.change(screen.getByPlaceholderText(/paste the token/i), { target: { value: 'tok-1' } })
      fireEvent.click(screen.getByText('Add'))
      await waitFor(() => expect(store.add).toHaveBeenCalled())
      expect(store.add.mock.calls[0][0]).toMatchObject({
        name: 'remote', transport: 'http', url: 'https://mcp.example/mcp',
        auth: { type: 'bearer' }, bearer_token: 'tok-1',
      })
    })

    it('does not add a bearer server with no token', async () => {
      render(<McpPanel />)
      fillRemote('remote')
      fireEvent.change(screen.getByRole('combobox', { name: /^auth/i }), { target: { value: 'bearer' } })
      await act(async () => { fireEvent.click(screen.getByText('Add')) })
      expect(store.add).not.toHaveBeenCalled()
    })

    it('adds a remote server for OAuth, with its scope', async () => {
      render(<McpPanel />)
      fillRemote('gh')
      fireEvent.change(screen.getByRole('combobox', { name: /^auth/i }), { target: { value: 'oauth' } })
      fireEvent.change(screen.getByPlaceholderText(/scope/i), { target: { value: 'repo' } })
      fireEvent.click(screen.getByText('Add'))
      await waitFor(() => expect(store.add).toHaveBeenCalled())
      expect(store.add.mock.calls[0][0]).toMatchObject({ auth: { type: 'oauth', scope: 'repo' } })
      expect(store.add.mock.calls[0][0].bearer_token).toBeUndefined()
    })

    it('edits an existing server to add a token, keeping the rest of its config', async () => {
      store.servers = [{ ...SERVER, name: 'remote', transport: 'http', command: null, url: 'https://x/mcp',
                         auth: { type: 'none' }, pinned: ['search'], project_id: 'p1', cwd: '/w',
                         connect_timeout: 45, call_timeout: 300 }]
      render(<McpPanel />)
      fromServerMenu('Edit server')
      const form = screen.getByRole('form', { name: 'Edit remote' })
      fireEvent.change(within(form).getByRole('combobox', { name: /^auth/i }), { target: { value: 'bearer' } })
      fireEvent.change(within(form).getByPlaceholderText(/paste the token/i), { target: { value: 'tok-2' } })
      fireEvent.click(within(form).getByText('Save'))
      await waitFor(() => expect(store.update).toHaveBeenCalled())
      expect(store.update.mock.calls[0][0]).toBe('remote')
      expect(store.update.mock.calls[0][1]).toMatchObject({
        name: 'remote', transport: 'http', url: 'https://x/mcp', trusted: true, enabled: true,
        pinned: ['search'], project_id: 'p1', cwd: '/w', connect_timeout: 45, call_timeout: 300,
        auth: { type: 'bearer' }, bearer_token: 'tok-2',
      })
    })

    it('keeps a stored token when the field is left empty', async () => {
      store.servers = [{ ...SERVER, name: 'remote', transport: 'http', command: null, url: 'https://x/mcp',
                         auth: { type: 'bearer', token_ref: 'mcp:remote:bearer' }, has_token: true }]
      render(<McpPanel />)
      fromServerMenu('Edit server')
      const form = screen.getByRole('form', { name: 'Edit remote' })
      expect(within(form).getByPlaceholderText(/stored — leave empty to keep/i)).toBeTruthy()
      fireEvent.click(within(form).getByText('Save'))
      await waitFor(() => expect(store.update).toHaveBeenCalled())
      expect(store.update.mock.calls[0][1].auth).toEqual({ type: 'bearer', token_ref: 'mcp:remote:bearer' })
      expect(store.update.mock.calls[0][1].bearer_token).toBeUndefined()
    })

    it('MCP › Server actions › edit', async () => {
      // editing a stdio server leaves an argument with a space in it intact
      store.servers = [{ ...SERVER, args: ['--root', '/Users/me/My Games'], env: { A: 'x,y' } }]
      render(<McpPanel />)
      fromServerMenu('Edit server')
      const form = screen.getByRole('form', { name: 'Edit fs' })
      fireEvent.click(within(form).getByText('Save'))
      await waitFor(() => expect(store.update).toHaveBeenCalled())
      expect(store.update.mock.calls[0][1]).toMatchObject({ args: ['--root', '/Users/me/My Games'], env: { A: 'x,y' } })
    })

    it('offers no edit on a provisioned server', () => {
      store.servers = [{ ...SERVER, name: 'fennara:game', provisioned: true, project_id: 'p1' }]
      render(<McpPanel />)
      openServerMenu()
      expect(screen.queryByRole('menuitem', { name: 'Edit server' })).toBeNull()
    })
  })

  // McpManager honours a per-server connect/call timeout (a Fennara call measured at 300s against a
  // 60s default), and nothing could set one.
  describe('timeouts', () => {
    it('adds a server with its own connect and call timeouts', async () => {
      render(<McpPanel />)
      fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'slow' } })
      fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'slow-mcp' } })
      fireEvent.change(screen.getByRole('spinbutton', { name: /connect timeout/i }), { target: { value: '45' } })
      fireEvent.change(screen.getByRole('spinbutton', { name: /call timeout/i }), { target: { value: '300' } })
      fireEvent.click(screen.getByText('Add'))
      await waitFor(() => expect(store.add).toHaveBeenCalled())
      expect(store.add.mock.calls[0][0]).toMatchObject({ connect_timeout: 45, call_timeout: 300 })
    })

    it('leaves the timeouts to the default when they are left blank', async () => {
      render(<McpPanel />)
      fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'x' } })
      fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'x' } })
      fireEvent.click(screen.getByText('Add'))
      await waitFor(() => expect(store.add).toHaveBeenCalled())
      expect(store.add.mock.calls[0][0]).toMatchObject({ connect_timeout: null, call_timeout: null })
    })

    it('shows a server\'s timeouts when editing, and clearing one returns it to the default', async () => {
      store.servers = [{ ...SERVER, connect_timeout: 45, call_timeout: 300 }]
      render(<McpPanel />)
      fromServerMenu('Edit server')
      const form = screen.getByRole('form', { name: 'Edit fs' })
      const call = within(form).getByRole('spinbutton', { name: /call timeout/i }) as HTMLInputElement
      expect(call.value).toBe('300')
      fireEvent.change(call, { target: { value: '' } })
      fireEvent.click(within(form).getByText('Save'))
      await waitFor(() => expect(store.update).toHaveBeenCalled())
      expect(store.update.mock.calls[0][1]).toMatchObject({ connect_timeout: 45, call_timeout: null })
    })

    it('refuses a timeout that is not a positive number of seconds', async () => {
      render(<McpPanel />)
      fireEvent.change(screen.getByPlaceholderText('my-server'), { target: { value: 'x' } })
      fireEvent.change(screen.getByPlaceholderText('npx -y @scope/server'), { target: { value: 'x' } })
      fireEvent.change(screen.getByRole('spinbutton', { name: /call timeout/i }), { target: { value: '0' } })
      await act(async () => { fireEvent.click(screen.getByText('Add')) })
      expect(store.add).not.toHaveBeenCalled()
    })
  })

  it('an ordinary server row exposes the remove control', () => {
    render(<McpPanel />)
    // Non-provisioned — establishes that 'Remove server' is the real query for the delete
    // control, so the next test's queryByLabelText being null actually means something.
    openServerMenu()
    expect(screen.getByRole('menuitem', { name: 'Remove server' })).toBeTruthy()
  })

  it('shows a provisioned server as Glyph-managed and offers no delete', () => {
    store.servers = [{ ...SERVER, name: 'fennara:game', provisioned: true, project_id: 'p1' }]
    render(<McpPanel />)
    expect(screen.getByText(/Provisioned/i)).toBeTruthy()
    openServerMenu()
    expect(screen.queryByRole('menuitem', { name: 'Remove server' })).toBeNull()
  })
})
