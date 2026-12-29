// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, act } from '@testing-library/react'
import { useSessionState, applyJoin, EMPTY_SLICE, type Slice } from '../store/sessionState'
import { useDelegations } from '../store/delegations'
import { api } from '../lib/api'
import { ConversationPane, Bubble } from './ConversationPane'
import { RunningNow } from './RunningNow'
import { ToolActionRow } from './ToolAction'
import { IdeCockpit } from './IdeCockpit'

const noop = { running: false, onEdit: () => {}, onRegenerate: () => {}, onBranch: () => {} }
const SID = 's-stream'

function feed(ev: Record<string, unknown>, sid = SID) {
  useSessionState.getState().handleEvent({ ...ev, session_id: sid } as any)
}

beforeEach(() => {
  vi.restoreAllMocks()
  Element.prototype.scrollIntoView = vi.fn()
  vi.spyOn(api, 'delegationEvents').mockResolvedValue([] as any)
  vi.spyOn(api, 'delegationBehaviours').mockResolvedValue([] as any)
  useSessionState.setState({ slices: {} })
  useDelegations.setState({ bySession: {}, openEvents: {}, openError: {} } as any)
})

describe('live file-write streaming across conversation, running strip, subagents, and cockpit', () => {
  it('shows a live streaming card in ConversationPane and RunningNow, then hands off cleanly to ToolActionRow', () => {
    feed({ type: 'run_started', task: 'Create helper', model: 'GLM-5' })
    render(
      <ConversationPane
        sessionId={SID}
        projectId={null}
        title="Test"
        disabled={false}
        onSend={async () => {}}
        onStop={() => {}}
        onExport={() => {}}
        onEdit={() => {}}
        onRegenerate={() => {}}
        onBranch={() => {}}
        category=""
        onSetCategory={() => {}}
      />,
    )

    act(() => {
      feed({
        type: 'tool_call_delta',
        index: 0,
        id: 'call_1',
        tool: 'files',
        args_delta: '{"action":"write","path":"src/utils/math.ts","content":"export const add = (a: number, b: number) => a + b\\n',
        reset: true,
      })
      feed({
        type: 'tool_call_delta',
        index: 0,
        id: 'call_1',
        tool: 'files',
        args_delta: 'export const sub = (a: number, b: number) => a - b',
        reset: false,
      })
    })

    // Live card renders path, WRITE badge, line count, streamed code, and cursor
    const card = document.querySelector('[data-live-file-write="write"]') as HTMLElement
    expect(card).toBeTruthy()
    expect(card.textContent).toContain('WRITE')
    expect(card.textContent).toContain('math.ts')
    expect(card.textContent).toContain('2 lines')
    expect(card.textContent).toContain('export const add')
    expect(card.textContent).toContain('export const sub')
    expect(card.querySelector('.g-cursor')).toBeTruthy()

    // RunningNow strip also announces the live file write
    const strip = document.querySelector('[data-running-now]') as HTMLElement
    expect(strip.textContent).toContain('writing utils/math.ts · 2 lines')

    // Once tool_call_start + tool_call_result land, live card hands off cleanly to ToolActionRow
    const finalArgs = JSON.stringify({
      action: 'write',
      path: 'src/utils/math.ts',
      content: 'export const add = (a: number, b: number) => a + b\nexport const sub = (a: number, b: number) => a - b',
    })
    act(() => {
      feed({ type: 'tool_call_start', id: 'call_1', tool: 'files', args_raw: finalArgs })
      feed({ type: 'tool_call_result', id: 'call_1', tool: 'files', ok: true, summary: 'write src/utils/math.ts', result: { ok: true }, ms: 4 })
    })

    expect(document.querySelector('[data-live-file-write]')).toBeNull()
    // Completed row carries the +2 line indicator and opens onto the rich FileCodeView
    expect(screen.getByText('+2')).toBeTruthy()
    fireEvent.click(screen.getByText('files').closest('button')!)
    expect(document.querySelector('[data-file-detail="write"]')).toBeTruthy()
    expect(document.querySelector('[data-file-code]')).toBeTruthy()
  })

  it('renders a live red/green diff preview for streaming edits and completed edits', () => {
    feed({ type: 'run_started', task: 'Fix bug', model: 'GLM-5' })
    feed({
      type: 'tool_call_delta',
      index: 0,
      id: 'edit_1',
      tool: 'files',
      args_delta: '{"action":"edit","path":"src/App.tsx","find":"oldLine1\\noldLine2","replace":"newLine1\\nnewLine2\\nnewLine3',
      reset: true,
    })

    render(
      <ConversationPane
        sessionId={SID}
        projectId={null}
        title="Test"
        disabled={false}
        onSend={async () => {}}
        onStop={() => {}}
        onExport={() => {}}
        onEdit={() => {}}
        onRegenerate={() => {}}
        onBranch={() => {}}
        category=""
        onSetCategory={() => {}}
      />,
    )

    const card = document.querySelector('[data-live-file-write="edit"]') as HTMLElement
    expect(card).toBeTruthy()
    expect(card.textContent).toContain('EDIT')
    expect(card.querySelectorAll('[data-diff-line="removed"]').length).toBe(2)
    expect(card.querySelectorAll('[data-diff-line="added"]').length).toBe(3)

    // Completed edit row opens onto the colored diff view as well
    const { container } = render(
      <ToolActionRow
        action={{
          id: 'edit_1',
          tool: 'files',
          args: JSON.stringify({ action: 'edit', path: 'src/App.tsx', find: 'a\nb', replace: 'c' }),
          status: 'done',
          summary: 'edit src/App.tsx',
          result: { ok: true },
          ms: 3,
        }}
      />,
    )
    fireEvent.click(container.querySelector('button')!)
    expect(container.querySelectorAll('[data-diff-line="removed"]').length).toBe(2)
    expect(container.querySelectorAll('[data-diff-line="added"]').length).toBe(1)
  })

  it('surfaces sub-agent live file writes on SubagentRow, RunningNow, and ConversationPane', async () => {
    feed({ type: 'run_started', task: 'Build UI', model: 'GLM-5' })
    feed({ type: 'delegation_started', id: 'd1', task: 'Write sidebar' })
    feed({
      type: 'tool_call_delta',
      index: 0,
      id: 'sub_c1',
      tool: 'files',
      delegation_id: 'd1',
      args_delta: '{"action":"write","path":"src/Sidebar.tsx","content":"export function Sidebar() {\\n  return null\\n}',
      reset: true,
    })

    // Collapsed SubagentRow reflects the live write
    const m = useSessionState.getState().get(SID).messages.find((x) => x.role === 'subagent')!
    const { container } = render(<Bubble {...noop} sessionId={SID} m={m} />)
    expect(container.querySelector('[data-now]')?.textContent).toContain('writing src/Sidebar.tsx · 3 lines')

    // RunningNow also shows it on the sub-agent's row
    const { container: rn } = render(
      <RunningNow sessionId={SID} openId={null} onToggle={() => {}} onMain={() => {}} />,
    )
    expect(rn.textContent).toContain('writing src/Sidebar.tsx · 3 lines')
  })

  it('streams directly into IdeCockpit without duplicating the row when tool_call_start lands', () => {
    feed({ type: 'run_started', task: 'Plan leaf' })
    feed({
      type: 'tool_call_delta',
      index: 0,
      id: 'c1',
      tool: 'files',
      args_delta: '{"action":"write","path":"src/game.js","content":"const fps = 60',
      reset: true,
    })

    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText('game.js')).toBeTruthy()
    expect(screen.getByText('const fps = 60')).toBeTruthy()
    expect(useSessionState.getState().get(SID).files).toHaveLength(1)

    act(() => {
      feed({
        type: 'tool_call_start',
        id: 'c1',
        tool: 'files',
        args_raw: JSON.stringify({ action: 'write', path: 'src/game.js', content: 'const fps = 60\n' }),
      })
      feed({ type: 'tool_call_result', id: 'c1', tool: 'files', ok: true, summary: 'write src/game.js', result: { ok: true }, ms: 2 })
    })

    // Upgraded in place: still 1 file, now marked done
    const files = useSessionState.getState().get(SID).files
    expect(files).toHaveLength(1)
    expect(files[0].status).toBe('done')
  })

  it('carries on cleanly across applyJoin when straddling a folded reset tool_call_delta', () => {
    const E = 'ep-1'
    let s: Slice = { ...EMPTY_SLICE, loaded: true, epoch: E, lastSeq: 1, running: true }
    s = applyJoin(s, {
      timeline: [],
      live: {
        running: true,
        epoch: E,
        seq: 3,
        persisted_upto: 0,
        truncated: false,
        tail: [
          {
            type: 'tool_call_delta',
            index: 0,
            id: 'c1',
            tool: 'files',
            args_delta: '{"action":"write","path":"a.ts","content":"hello"}',
            reset: true,
            seq: 3,
            seq_first: 1,
            epoch: E,
          } as any,
        ],
      },
    })
    expect(s.streamingWrites).toHaveLength(1)
    expect(s.streamingWrites[0].parsed?.content).toBe('hello')
  })

  it('does not wipe live streamingWrites when interleaved reasoning or assistant tokens arrive', () => {
    feed({ type: 'run_started', task: 'Write file', model: 'GLM-5' })
    feed({
      type: 'tool_call_delta',
      index: 0,
      id: 'c1',
      tool: 'files',
      args_delta: '{"action":"write","path":"src/a.ts","content":"export const x = 1',
      reset: true,
    })
    feed({ type: 'reasoning_token', delta: 'also checking imports...' })
    feed({ type: 'assistant_token', delta: '\n' })

    const s = useSessionState.getState().get(SID)
    expect(s.streamingWrites).toHaveLength(1)
    expect(s.streamingWrites[0].parsed?.path).toBe('src/a.ts')
    expect(s.streamingWrites[0].parsed?.content).toBe('export const x = 1')
  })

  it('preserves each turn\'s reasoning chronologically above its tool call instead of overwriting it', () => {
    feed({ type: 'run_started', task: 'Multi-step', model: 'GLM-5' })
    render(
      <ConversationPane
        sessionId={SID}
        projectId={null}
        title="Test"
        disabled={false}
        onSend={async () => {}}
        onStop={() => {}}
        onExport={() => {}}
        onEdit={() => {}}
        onRegenerate={() => {}}
        onBranch={() => {}}
        category=""
        onSetCategory={() => {}}
      />,
    )

    act(() => {
      feed({ type: 'reasoning_token', delta: 'Turn 1: planning file A' })
      feed({
        type: 'tool_call_start',
        id: 'c1',
        tool: 'files',
        args_raw: JSON.stringify({ action: 'write', path: 'src/a.ts', content: 'export const a = 1' }),
      })
      feed({ type: 'tool_call_result', id: 'c1', tool: 'files', ok: true, summary: 'write src/a.ts', result: { ok: true }, ms: 3 })
      feed({ type: 'reasoning_token', delta: 'Turn 2: now planning file B' })
    })

    // Turn 1's reasoning is preserved as a collapsible chronological thought row above tool c1
    const s = useSessionState.getState().get(SID)
    expect(s.reasoningDraft).toBe('Turn 2: now planning file B')
    const thought = s.messages.find((m) => m.role === 'thought')
    expect(thought?.reasoning).toBe('Turn 1: planning file A')

    // Click to expand Turn 1's reasoning row and confirm its text is still there
    const reasoningBtn = screen.getByRole('button', { name: /Reasoning.*1 line/i })
    fireEvent.click(reasoningBtn)
    expect(screen.getByText('Turn 1: planning file A')).toBeTruthy()
    // Turn 2's live reasoning is also visible simultaneously
    expect(screen.getByText('Turn 2: now planning file B')).toBeTruthy()
  })

  it('keeps finished file writes visible under an active burst, and settles sub-agent writes into receipts', () => {
    feed({ type: 'run_started', task: 'Edit files', model: 'GLM-5' })
    render(
      <ConversationPane
        sessionId={SID}
        projectId={null}
        title="Test"
        disabled={false}
        onSend={async () => {}}
        onStop={() => {}}
        onExport={() => {}}
        onEdit={() => {}}
        onRegenerate={() => {}}
        onBranch={() => {}}
        category=""
        onSetCategory={() => {}}
      />,
    )

    act(() => {
      // Two consecutive tool calls form a burst: a read followed by a write
      feed({ type: 'tool_call_start', id: 'r1', tool: 'files', args_raw: JSON.stringify({ action: 'read', path: 'src/a.ts' }) })
      feed({ type: 'tool_call_result', id: 'r1', tool: 'files', ok: true, summary: 'read src/a.ts', result: { ok: true, content: 'x' }, ms: 2 })
      feed({ type: 'tool_call_start', id: 'w1', tool: 'files', args_raw: JSON.stringify({ action: 'write', path: 'src/b.ts', content: 'line1\nline2' }) })
      feed({ type: 'tool_call_result', id: 'w1', tool: 'files', ok: true, summary: 'write src/b.ts', result: { ok: true }, ms: 3 })
    })

    // Burst header is present AND the finished write row stays visible under it (not hidden)
    expect(document.querySelector('[data-burst]')).toBeTruthy()
    expect(screen.getByText(/write src\/b\.ts/)).toBeTruthy()
    expect(screen.getByText('+2')).toBeTruthy()

    // Sub-agent writes a file: streams live, then settles into a compact receipt until delegation completes
    act(() => {
      feed({ type: 'delegation_started', id: 'd1', task: 'Build widget' })
      feed({
        type: 'tool_call_delta',
        index: 0,
        id: 'sw1',
        tool: 'files',
        delegation_id: 'd1',
        args_delta: '{"action":"write","path":"src/Widget.tsx","content":"export const W = 1',
        reset: true,
      })
    })
    expect(document.querySelector('[data-live-file-write="write"]')).toBeTruthy()

    act(() => {
      feed({
        type: 'tool_call_start',
        id: 'sw1',
        tool: 'files',
        delegation_id: 'd1',
        args_raw: JSON.stringify({ action: 'write', path: 'src/Widget.tsx', content: 'export const W = 1\n' }),
      })
      feed({
        type: 'tool_call_result',
        id: 'sw1',
        tool: 'files',
        delegation_id: 'd1',
        ok: true,
        summary: 'write src/Widget.tsx',
        result: { ok: true },
        ms: 4,
      })
    })
    expect(document.querySelector('[data-live-file-write]')).toBeNull()
    const receipts = document.querySelector('[data-subagent-write-receipts]') as HTMLElement
    expect(receipts).toBeTruthy()
    expect(receipts.textContent).toContain('Widget.tsx')

    // Once the sub-agent completes, the ephemeral receipt clears cleanly
    act(() => {
      feed({ type: 'delegation_complete', id: 'd1', ok: true, status: 'done', result: 'Done' })
    })
    expect(document.querySelector('[data-subagent-write-receipts]')).toBeNull()
  })
})
