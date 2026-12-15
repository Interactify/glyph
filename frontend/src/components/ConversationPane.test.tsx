// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { api } from '../lib/api'
import { ConversationPane } from './ConversationPane'
import { useProjects } from '../store/projects'
import { useSettings } from '../store/settings'
import { useSessionState, EMPTY_SLICE } from '../store/sessionState'
import { useParts } from '../store/parts'
import { useSessions } from '../store/sessions'
import { useClarify } from '../store/clarify'
import { useLlmQueue } from '../store/llmQueue'

const noop = () => {}

function renderPane(onSend: ReturnType<typeof vi.fn>) {
  return render(
    <ConversationPane
      sessionId="s1"
      projectId="p1"
      title="Test"
      disabled={false}
      onSend={onSend}
      onStop={noop}
      onExport={noop}
      onEdit={noop}
      onRegenerate={noop}
      onBranch={noop}
      category=""
      onSetCategory={noop}
    />,
  )
}

beforeEach(() => {
  vi.restoreAllMocks()
  // Most tests here don't care about parts/sessions — default to the 0-part case (no
  // network call left dangling) and let the parts-selector describe block override per test.
  vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [] })
  // Most tests here don't care about delivery either — default to "nothing to deliver" so
  // they don't leave a dangling network call, and let the delivery describe block override it.
  useParts.setState({ parts: [], selectedId: null, loading: false })
  useSessions.setState({ sessions: [], selectedId: null })
})

describe('ConversationPane attachments', () => {
  it('uploads an attached file, shows a chip, and sends its handle', async () => {
    vi.spyOn(api, 'uploadAttachment').mockResolvedValue({ ok: true, id: 'att-1', kind: 'text', name: 'report.pdf', chars: 42 })
    const onSend = vi.fn()
    const { container } = renderPane(onSend)

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    const file = new File(['dummy'], 'report.pdf', { type: 'application/pdf' })
    fireEvent.change(fileInput, { target: { files: [file] } })

    // Chip shows the filename once uploaded.
    expect(await screen.findByText('report.pdf')).toBeTruthy()
    await waitFor(() => expect(api.uploadAttachment).toHaveBeenCalledWith('s1', file))

    // Attachment-only send (no typed text) is allowed and carries the handle.
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(onSend).toHaveBeenCalled())
    const attArg = onSend.mock.calls[0][5]
    expect(attArg).toEqual([{ id: 'att-1', name: 'report.pdf', kind: 'text' }])
  })

  it('marks a rejected upload as failed and excludes it from send', async () => {
    vi.spyOn(api, 'uploadAttachment').mockResolvedValue({ ok: false, error: 'unsupported file type: .exe' })
    const onSend = vi.fn()
    const { container } = renderPane(onSend)

    const fileInput = container.querySelector('input[type="file"]') as HTMLInputElement
    fireEvent.change(fileInput, { target: { files: [new File(['x'], 'bad.exe')] } })

    expect(await screen.findByText('failed')).toBeTruthy()
    // Type text so send is allowed, then confirm no attachment handle rides along.
    fireEvent.change(screen.getByPlaceholderText(/Ask Glyph/i), { target: { value: 'hello' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(onSend).toHaveBeenCalled())
    expect(onSend.mock.calls[0][5]).toBeUndefined()
  })
})

// ---- `/think` states what is inherited, and from which layer -----------------------------------
// The backend resolves task > project, and below those sends nothing (the server's own default).
// The pill used to be handed a global setting with the source hardcoded to "global default", so a
// project set to `medium` made the menu say "no level set anywhere" while the run thought at `medium`.
// The think pill left the composer's row (redesign A2 Task 2); the level is chosen from the `/think`
// completion list now, and that is where the string lives.

function seedProject(effort: string) {
  useProjects.setState({
    projects: [{ id: 'p1', name: 'P', role: '', reasoning_effort: effort }],
    selectedId: 'p1',
  })
}

const openThink = () =>
  fireEvent.change(screen.getByRole('textbox', { name: /message to glyph/i }), { target: { value: '/think ' } })

describe('ConversationPane /think inheritance', () => {
  // The hint as the list shows it: the live region beside the list says the selected row too (M11).
  const inList = () => within(screen.getByRole('listbox', { name: /commands/i }))
  beforeEach(() => {
    seedProject('')
  })

  it("names the project as the source when the project sets a level", () => {
    seedProject('medium')
    renderPane(vi.fn())
    openThink()
    expect(inList().getByText(/inherits medium from the project/i)).toBeTruthy()
  })

  it('says nothing is set only when nothing really is', () => {
    renderPane(vi.fn())
    openThink()
    expect(inList().getByText(/no level set anywhere/i)).toBeTruthy()
  })

  it('announces the list it opens', () => {
    renderPane(vi.fn())
    openThink()
    const field = screen.getByRole('textbox', { name: /message to glyph/i })
    expect(field.getAttribute('aria-autocomplete')).toBe('list')
    expect(field.getAttribute('aria-controls')).toBe(screen.getByRole('listbox', { name: /commands/i }).id)
  })
})

describe('ConversationPane reasoning visibility', () => {
  // These are the only tests that seed messages, which is what triggers the auto-scroll effect —
  // and jsdom has no scrollIntoView. Stub it so the render doesn't throw.
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => {}
  })

  const seedFinishedTurn = (reasoning: string) =>
    useSessionState.setState({
      slices: {
        s1: {
          ...EMPTY_SLICE,
          loaded: true,
          messages: [
            { id: 'm1', role: 'assistant', content: 'Hej!', reasoning, at: 1755300000000 },
          ],
        },
      },
    })

  it('shows a finished turn\'s reasoning without needing a click', () => {
    // The whole point of a thinking panel is that you can see the thinking. It used to collapse
    // to a faint one-line header the moment the run ended, so on a 3-second reply the thoughts
    // were effectively invisible.
    seedFinishedTurn('The user greeted me in Danish, so I answer in Danish.')
    renderPane(vi.fn())
    expect(screen.getByText(/The user greeted me in Danish/)).toBeTruthy()
  })

  it('can still be collapsed away', () => {
    seedFinishedTurn('Some long deliberation.')
    renderPane(vi.fn())
    fireEvent.click(screen.getByRole('button', { name: /reasoning/i }))
    expect(screen.queryByText(/Some long deliberation/)).toBeNull()
  })

  it('counts a single line as "1 line", not "1 lines"', () => {
    seedFinishedTurn('One single thought.')
    renderPane(vi.fn())
    expect(screen.getByRole('button', { name: /1 line[^s]/i })).toBeTruthy()
  })
})

describe('ConversationPane Verify default', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    useSettings.setState((s) => ({ settings: { ...s.settings, verify_before_done: undefined } }))
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE } } })
  })

  it('sends with verify OFF when the setting is unset, so asking a question needs no toggling', async () => {
    const onSend = vi.fn()
    renderPane(onSend)
    fireEvent.change(screen.getByPlaceholderText(/Ask Glyph/i), { target: { value: 'hvad gor denne fil?' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(onSend).toHaveBeenCalled())
    expect(onSend.mock.calls[0][4]).toBe(false)
  })

  it('honours the setting when the user turns the default back on', async () => {
    useSettings.setState((s) => ({ settings: { ...s.settings, verify_before_done: true } }))
    const onSend = vi.fn()
    renderPane(onSend)
    fireEvent.change(screen.getByPlaceholderText(/Ask Glyph/i), { target: { value: 'byg noget' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send' }))
    await waitFor(() => expect(onSend).toHaveBeenCalled())
    expect(onSend.mock.calls[0][4]).toBe(true)
  })
})

// ---- the working-dir control becomes a part selector once a project has 2+ parts -------------
// A Glyph "project" can be several repositories (its parts). With one repo, "the session's
// folder" is unambiguous. With several, the same free-text path reads as though the session is
// confined to one repository — misleading, since the whole project is always in scope and the
// working dir only decides where shell commands/relative paths default to.

const part = (id: string, name: string, root_dir: string) =>
  ({ id, name, root_dir, repo_slug: null, kind: '', is_default: 0 })

const session = (over: Partial<import('../lib/api').Session> = {}) =>
  ({ id: 's1', project_id: 'p1', title: 'Test', status: 'idle', pinned: 0, ...over })

describe('ConversationPane working-directory control — multi-part projects', () => {
  it('shows a part selector (not the free-text path) once the project has 2+ parts', async () => {
    vi.spyOn(api, 'getParts').mockResolvedValue({
      parts: [part('a', 'api', '/srv/api'), part('b', 'render', '/srv/render')],
    })
    renderPane(vi.fn())
    expect(await screen.findByText('api')).toBeTruthy()
    expect(screen.getByText('render')).toBeTruthy()
    expect(screen.queryByPlaceholderText(/no folder selected/i)).toBeNull()
  })

  it('names the selector as where the session starts, and says the whole project stays in scope', async () => {
    vi.spyOn(api, 'getParts').mockResolvedValue({
      parts: [part('a', 'api', '/srv/api'), part('b', 'render', '/srv/render')],
    })
    renderPane(vi.fn())
    await screen.findByText('api')
    // A compact pill now (redesign A2 Task 2): the name is the select's label, and the sentence
    // about scope is the pill's title.
    const picker = screen.getByLabelText(/session starts in/i)
    expect(picker.closest('label')!.getAttribute('title')).toMatch(/whole project/i)
  })

  it('saves the chosen part\'s root_dir through the existing working-dir save path', async () => {
    vi.spyOn(api, 'getParts').mockResolvedValue({
      parts: [part('a', 'api', '/srv/api'), part('b', 'render', '/srv/render')],
    })
    const setWorkingDir = vi.spyOn(api, 'setSessionWorkingDir').mockResolvedValue('/srv/render')
    useSessions.setState({ sessions: [session({ working_dir: '/srv/api' })], selectedId: 's1' })
    renderPane(vi.fn())
    await screen.findByText('api')
    fireEvent.change(screen.getByLabelText(/session starts/i), { target: { value: 'b' } })
    await waitFor(() => expect(setWorkingDir).toHaveBeenCalledWith('s1', '/srv/render'))
  })

  it('keeps the free-text folder control when the project has only one part', async () => {
    vi.spyOn(api, 'getParts').mockResolvedValue({ parts: [part('a', 'api', '/srv/api')] })
    renderPane(vi.fn())
    await waitFor(() => expect(api.getParts).toHaveBeenCalled())
    expect(screen.getByPlaceholderText(/no folder selected/i)).toBeTruthy()
    expect(screen.queryByLabelText(/session starts/i)).toBeNull()
  })

  it('shows a working_dir that matches no part honestly, instead of silently snapping to one', async () => {
    vi.spyOn(api, 'getParts').mockResolvedValue({
      parts: [part('a', 'api', '/srv/api'), part('b', 'render', '/srv/render')],
    })
    useSessions.setState({ sessions: [session({ working_dir: '/home/alice/scratch' })], selectedId: 's1' })
    renderPane(vi.fn())
    await screen.findByText('api')
    const select = screen.getByLabelText(/session starts/i) as HTMLSelectElement
    expect(select.value).not.toBe('a')
    expect(select.value).not.toBe('b')
    expect(screen.getByText(/\/home\/alice\/scratch/)).toBeTruthy()
  })
})

// ---- the conversation's Deliver card is gone (9/10) ---------------------------------------------
// It read "The fix is on <branch> in <repo>" with a Deliver button (push + open a PR), and its
// attribution put it in a brand-new, empty session. Merging a branch into the default branch now
// lives in the Changes tab, asked as "merge into main?" (ChangesPanel.test.tsx). The conversation
// neither asks the server about delivery nor shows any such card.
describe('ConversationPane — no delivery card', () => {
  it('a fresh session reads no delivery status and shows no Deliver card', async () => {
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    renderPane(vi.fn())
    await new Promise((r) => setTimeout(r, 0))
    expect(screen.queryByRole('button', { name: /deliver/i })).toBeNull()
    expect(screen.queryByText(/The fix is on/)).toBeNull()
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes('/delivery'))).toBe(false)
    expect('getDelivery' in api).toBe(false)
  })
})

// The chat used to offer two canned-prompt cards — "Plan the work from here" and "File findings
// as tasks" — the moment an answer ran long. Both capabilities now live in tools the chat model
// owns (plan_from_here, file_findings): the model calls them itself, and a finished run OFFERS one
// by posting it as Glyph's own message, so the person still meets the capability in conversation
// instead of in a panel. The cards themselves — and the length-based condition that showed them —
// are gone; a long answer must render neither, while the OTHER end-of-run card (Clarify)
// keeps rendering under their own, unrelated conditions.
describe('ConversationPane — the canned-prompt cards are gone', () => {
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => {}
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE } } })
    useClarify.setState({ pending: [] })
  })

  afterEach(() => {
    useClarify.setState({ pending: [] })
  })

  const seedAnswer = (content: string) =>
    useSessionState.setState({
      slices: { s1: { ...EMPTY_SLICE, loaded: true,
        messages: [{ id: 'm1', role: 'assistant', content, at: 1755300000000 }] } },
    })

  it('an answer is set for reading: kept near 70 characters a line, with room between paragraphs', () => {
    seedAnswer('## Hovedkonklusion\n\nFørste afsnit.\n\nAndet afsnit.')
    const { container } = renderPane(vi.fn())
    const md = container.querySelector('.md-reading') as HTMLElement
    expect(md).toBeTruthy()
    expect(md.style.maxWidth).toBe('70ch')
    expect(md.textContent).toContain('Første afsnit.')
  })

  it('a note under an answer is one quiet line until opened, so the answer is not buried', () => {
    useSessionState.setState({
      slices: { s1: { ...EMPTY_SLICE, loaded: true, messages: [
        { id: 'm1', role: 'assistant', content: 'Svaret.', at: 1755300000000 },
        { id: 'n1', role: 'note', at: 1755300001000,
          content: 'Checked 18 file references in this answer: 3 could not be confirmed\n`queue.js:46` (more than one file)\n`queue.js:11` (more than one file)' },
      ] } },
    })
    renderPane(vi.fn())
    const toggle = screen.getByRole('button', { name: /citations/i })
    expect(toggle.getAttribute('aria-expanded')).toBe('false')
    expect(toggle.textContent).toContain('3 could not be confirmed')
    expect(screen.queryByText(/queue\.js:11/)).toBeNull()
    fireEvent.click(toggle)
    expect(toggle.getAttribute('aria-expanded')).toBe('true')
    expect(screen.getByText(/queue\.js:11/)).toBeTruthy()
  })

  it('renders neither control for a long answer that used to trigger both', () => {
    seedAnswer('Finding: '.repeat(200))
    renderPane(vi.fn())
    expect(screen.queryByText(/Plan the work from here/i)).toBeNull()
    expect(screen.queryByText(/File findings as tasks/i)).toBeNull()
    expect(screen.queryByRole('button', { name: /file .*findings/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /plan the work/i })).toBeNull()
  })

  it('still shows a pending clarify question, under its own unrelated condition', () => {
    seedAnswer('Finding: '.repeat(200))
    useClarify.setState({ pending: [{ id: 'c1', question: 'Which folder?', options: [], multi: false }] })
    renderPane(vi.fn())
    expect(screen.getByText('Which folder?')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /file .*findings/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /plan the work/i })).toBeNull()
  })
})

describe('ConversationPane waiting for a video', () => {
  const call = (session: string | undefined, state: 'running' | 'waiting_media') =>
    ({ id: 'c1', model: 'qwen', state, kind: 'video' as const, since: 1, elapsed_ms: 0, server: 'chip', session })
  beforeEach(() => {
    Element.prototype.scrollIntoView = () => {}
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true, model: 'qwen' } } })
    useSettings.setState((s) => ({ settings: { ...s.settings, model_servers: [
      { id: 'chip', name: 'Chip', base_url: 'http://x/v1', api_key: '', parallel: 1 }] } as never }))
  })
  afterEach(() => useLlmQueue.setState({ calls: [] }))

  it('says so while this session\'s call is held at the video gate, and stops when it is not', async () => {
    useLlmQueue.setState({ calls: [call('s1', 'waiting_media')] })
    renderPane(vi.fn())
    expect(await screen.findByText(/waiting — a video is rendering on Chip/)).toBeTruthy()
    useLlmQueue.setState({ calls: [call('s1', 'running')] })
    await waitFor(() => expect(screen.queryByText(/a video is rendering/)).toBeNull())
  })

  it('names an image when an image renders', async () => {
    useLlmQueue.setState({ calls: [{ ...call('s1', 'waiting_media'), kind: 'image' as const }] })
    renderPane(vi.fn())
    expect(await screen.findByText(/waiting — an image is rendering on Chip/)).toBeTruthy()
  })

  it('stays quiet for another session\'s held call', () => {
    useLlmQueue.setState({ calls: [call('s2', 'waiting_media')] })
    renderPane(vi.fn())
    expect(screen.queryByText(/a video is rendering/)).toBeNull()
  })
})

// Spec 2026-10-16 §3: a turn's work is one line once its answer lands; runs of tools are one line.
describe('ConversationPane — the work folds', () => {
  const T0 = 1755300000000
  const msg = (id: string, role: string, extra: object = {}) =>
    ({ id, role, content: role === 'thought' ? `thinking ${id}` : role === 'tool' ? '' : `${role} ${id}`,
       at: T0 + Number(id.replace(/\D/g, '')) * 1000, ...extra }) as any
  const tool = (id: string, extra: object = {}) => msg(id, 'tool', { tool: 'shell', status: 'done', ms: 50, ...extra })
  const seed = (messages: any[], running = false) =>
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running, messages } } })

  it('an answered turn shows one work line, not its thoughts', () => {
    seed([msg('u1', 'user'), msg('t2', 'thought'), tool('c3'), tool('c4'), msg('a5', 'assistant')])
    const { container } = renderPane(vi.fn())
    expect(screen.queryByText('thinking t2')).toBeNull()
    expect(container.querySelectorAll('[data-work]')).toHaveLength(1)
    expect(screen.getByText(/Took/).textContent).toContain('2 steps · 1 note')
    expect(screen.getByText('assistant a5')).toBeTruthy()
  })

  it('narration is quiet: no THOUGHT header over it', () => {
    seed([msg('u1', 'user'), msg('t2', 'thought')], true)
    renderPane(vi.fn())
    expect(screen.getByText('thinking t2').closest('.prose-face')).not.toBeNull()
    expect(screen.queryByText(/^thought$/i)).toBeNull()
  })

  it('the pane stays on the newest rows when the tail folds', () => {
    const tools = Array.from({ length: 200 }, (_, i) => tool(`c${i + 2}`))
    seed([msg('u1', 'user'), ...tools], true)
    renderPane(vi.fn())
    act(() => seed([msg('u1', 'user'), ...tools, msg('a999', 'assistant')]))
    expect(screen.getByText('assistant a999')).toBeTruthy()
    expect(screen.queryByText(/earlier message/)).toBeNull()
  })

  it('an opened burst stays open while it grows', () => {
    seed([msg('u1', 'user'), tool('c2'), tool('c3')], true)
    const { container } = renderPane(vi.fn())
    const line = () => container.querySelector('[data-burst] button') as HTMLElement
    fireEvent.click(line())
    expect(line().getAttribute('aria-expanded')).toBe('true')
    act(() => seed([msg('u1', 'user'), tool('c2'), tool('c3'), tool('c4', { tool: 'files' })], true))
    expect(line().getAttribute('aria-expanded')).toBe('true')
    expect(line().textContent).toContain('3 steps')
  })

  it('the conversation itself no longer says "thinking…" at its end — the strip does', () => {
    seed([msg('u1', 'user')], true)
    renderPane(vi.fn())
    expect(screen.queryByText(/thinking…/)).toBeNull()
  })
})

// Spec 2026-10-16 §2: what runs is said above the composer, and any sub-agent's thread opens from it
// — even one whose row is far above the window of rows on the page.
describe('ConversationPane — the running-now strip', () => {
  const T0 = 1755300000000
  const sub = { id: 'r-d1', role: 'subagent', content: 'Write the feature tests', refId: 'd1', status: 'running',
                summary: 'Report: 18/18 green', at: T0 } as any
  const filler = Array.from({ length: 400 }, (_, i) =>
    ({ id: `a${i}`, role: i % 2 ? 'assistant' : 'user', content: `row ${i}`, at: T0 + i }) as any)
  const seed = (messages: any[], running = true) =>
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running, runStartedAt: Date.now(), messages } } })

  it('names a running sub-agent and opens its thread in the drawer, though its row is off the page', () => {
    seed([sub, ...filler])
    const { container } = renderPane(vi.fn())
    const strip = container.querySelector('[data-running-now]') as HTMLElement
    expect(strip).toBeTruthy()
    fireEvent.click(within(strip).getByText('Write the feature tests'))
    expect(container.querySelector('[data-thread-drawer]')).toBeTruthy()
    expect(within(container.querySelector('[data-thread-drawer]') as HTMLElement).getByText('Report: 18/18 green')).toBeTruthy()
    fireEvent.click(within(strip).getByText('Write the feature tests'))
    expect(container.querySelector('[data-thread-drawer]')).toBeNull()
  })

  it('is gone when nothing runs', () => {
    seed([{ ...sub, status: 'done' }], false)
    const { container } = renderPane(vi.fn())
    expect(container.querySelector('[data-running-now]')).toBeNull()
  })
})

describe('ConversationPane — the strip\'s drawer, found from every row', () => {
  const T0 = 1755300000000
  const seed = (messages: any[], running = true) =>
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running, runStartedAt: Date.now(), messages } } })

  it('a running second opinion opens too, though it sits folded on the answer it checks', async () => {
    const { answerDigest, SECOND_OPINION_PLAYBOOK } = await import('../lib/secondOpinion')
    const answer = { id: 'a1', role: 'assistant', content: 'The answer.', at: T0 }
    const so = { id: 'r-v1', role: 'subagent', content: 'Second opinion', refId: 'v1', status: 'running',
                 playbook: SECOND_OPINION_PLAYBOOK, answerDigest: answerDigest('The answer.'), summary: 'checking', at: T0 + 1 }
    seed([answer, so])
    const { container } = renderPane(vi.fn())
    const strip = container.querySelector('[data-running-now]') as HTMLElement
    fireEvent.click(within(strip).getByText(/Second opinion/))
    expect(container.querySelector('[data-thread-drawer]')).toBeTruthy()
  })

  it('a drawer whose sub-agent has finished still says whose it is and can be closed', () => {
    const sub = { id: 'r-d1', role: 'subagent', content: 'Write the tests', refId: 'd1', status: 'running', summary: 'done it', at: T0 }
    seed([sub])
    const { container } = renderPane(vi.fn())
    fireEvent.click(within(container.querySelector('[data-running-now]') as HTMLElement).getByText('Write the tests'))
    act(() => seed([{ ...sub, status: 'done' }], false))
    const drawer = container.querySelector('[data-thread-drawer]') as HTMLElement
    expect(drawer).toBeTruthy()
    const strip = container.querySelector('[data-running-now]') as HTMLElement
    expect(within(strip).getByText('Write the tests')).toBeTruthy()
    fireEvent.click(within(strip).getByRole('button', { name: /close/i }))
    expect(container.querySelector('[data-running-now]')).toBeNull()
  })
})

describe('ConversationPane — what is above the window is counted in messages', () => {
  it('a folded turn above counts as every row it holds, not as one', () => {
    const T0 = 1755300000000
    const rows: any[] = []
    for (let t = 0; t < 160; t++) {
      const b = t * 10
      rows.push({ id: `u${t}`, role: 'user', content: `ask ${t}`, at: T0 + b },
                { id: `c${t}a`, role: 'tool', tool: 'shell', status: 'done', content: '', at: T0 + b + 1, ms: 1 },
                { id: `c${t}b`, role: 'tool', tool: 'shell', status: 'done', content: '', at: T0 + b + 2, ms: 1 },
                { id: `a${t}`, role: 'assistant', content: `answer ${t}`, at: T0 + b + 3 })
    }
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, messages: rows } } })
    renderPane(vi.fn())
    // 480 items (user, work line, answer per turn); the last 150 are on the page, so the 330 above
    // are 110 whole turns — 440 messages.
    expect(screen.getByText(/earlier messages/).textContent).toContain('440 earlier messages')
  })
})

describe('ConversationPane — the window keeps its place when the tail it is anchored in folds', () => {
  it('an answer landing on a tail longer than a page leaves the newest rows on the page', () => {
    const T0 = 1755300000000
    // Alternating narration and single steps: no two tools in a row, so no burst — 400 items in
    // the tail chunk, and the window's anchor sits inside it.
    const tail: any[] = []
    for (let i = 0; i < 200; i++) {
      tail.push({ id: `t${i}`, role: 'thought', content: `step note ${i}`, at: T0 + i * 2 },
                { id: `c${i}`, role: 'tool', tool: 'shell', status: 'done', content: '', at: T0 + i * 2 + 1, ms: 1 })
    }
    const history: any[] = Array.from({ length: 300 }, (_, i) =>
      ({ id: `h${i}`, role: i % 2 ? 'assistant' : 'user', content: `old ${i}`, at: T0 - 1000 + i }))
    const before = [...history, { id: 'u', role: 'user', content: 'go', at: T0 - 1 }, ...tail]
    useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true, messages: before } } })
    renderPane(vi.fn())
    expect(screen.getByText('step note 199')).toBeTruthy()
    act(() => useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: false,
      messages: [...before, { id: 'ans', role: 'assistant', content: 'the answer', at: T0 + 1000 }] } } }))
    // The tail is one work line now; the answer and the turn's message are on the page, and the
    // window did not fall back to the top of the session.
    expect(screen.getByText('the answer')).toBeTruthy()
    expect(screen.getByText('go')).toBeTruthy()
    expect(screen.queryByText('old 0')).toBeNull()
  })
})

describe('ConversationPane — a step you opened stays open when it joins a burst', () => {
  it('the second tool call does not fold the first one away while you read it', () => {
    const T0 = 1755300000000
    const c2 = { id: 'm2', role: 'tool', refId: 'c2', tool: 'shell', args: JSON.stringify({ command: 'php artisan test' }),
                 status: 'done', summary: 'exit 0', result: { stdout: 'OK (18 tests)' }, content: '', at: T0 + 1, ms: 5 }
    const c3 = { id: 'm3', role: 'tool', refId: 'c3', tool: 'shell', args: JSON.stringify({ command: 'git status' }),
                 status: 'running', content: '', at: T0 + 2 }
    const seed = (messages: any[]) =>
      useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true, messages } } })
    seed([{ id: 'u', role: 'user', content: 'go', at: T0 }, c2])
    const { container } = renderPane(vi.fn())
    const step = () => screen.getAllByText(/php artisan test/)[0].closest('button') as HTMLElement
    fireEvent.click(step())
    expect(step().getAttribute('aria-expanded')).toBe('true')
    act(() => seed([{ id: 'u', role: 'user', content: 'go', at: T0 }, c2, c3]))
    expect((container.querySelector('[data-burst] > button') as HTMLElement).getAttribute('aria-expanded')).toBe('true')
    expect(step().getAttribute('aria-expanded')).toBe('true')
  })
})

describe('ConversationPane — a running step you opened stays when it finishes', () => {
  it('opened under a closed burst, it does not vanish into the line when it returns', () => {
    const T0 = 1755300000000
    const c2 = { id: 'm22', role: 'tool', refId: 'c22', tool: 'shell', args: JSON.stringify({ command: 'ls' }),
                 status: 'done', summary: 'exit 0', content: '', at: T0 + 101, ms: 5 }
    const c3 = { id: 'm23', role: 'tool', refId: 'c23', tool: 'shell', args: JSON.stringify({ command: 'php artisan test' }),
                 status: 'running', content: '', at: T0 + 102 }
    const seed = (messages: any[]) =>
      useSessionState.setState({ slices: { s1: { ...EMPTY_SLICE, loaded: true, running: true, messages } } })
    seed([{ id: 'u', role: 'user', content: 'go', at: T0 }, c2, c3])
    renderPane(vi.fn())
    const step = () => screen.getAllByText(/php artisan test/)[0]?.closest('button') as HTMLElement | undefined
    fireEvent.click(step()!)
    act(() => seed([{ id: 'u', role: 'user', content: 'go', at: T0 }, c2,
                    { ...c3, status: 'done', summary: 'exit 0', ms: 900, result: { stdout: 'OK' } }]))
    expect(step()?.getAttribute('aria-expanded')).toBe('true')
  })
})
