import { describe, it, expect, beforeEach } from 'vitest'
import { useSessionState, fileCounts } from './sessionState'

beforeEach(() => useSessionState.setState({ slices: {} }))

const h = (e: any) => useSessionState.getState().handleEvent(e)
const slice = (id: string) => useSessionState.getState().get(id)

describe('per-session state', () => {
  it('routes events to the right session, keeping others intact', () => {
    h({ type: 'run_started', task: 'A', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'hello from 1', session_id: 's1' })
    // a different session runs to completion in the background
    h({ type: 'run_started', task: 'B', session_id: 's2' })
    h({ type: 'assistant_message_complete', content: 'answer 2', session_id: 's2' })
    h({ type: 'run_finished', session_id: 's2' })

    expect(slice('s1').draft).toBe('hello from 1')
    expect(slice('s1').running).toBe(true)
    expect(slice('s2').running).toBe(false)
    expect(slice('s2').messages.at(-1)?.content).toBe('answer 2')
    // s1 was untouched by s2's events
    expect(slice('s1').messages).toHaveLength(0)
  })

  it('logs tools inline + in activity with duration', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'c1', tool: 'shell', args_raw: '{}', session_id: 's1' })
    expect(slice('s1').activity[0].status).toBe('running')
    h({ type: 'tool_call_result', id: 'c1', tool: 'shell', ok: true, summary: 'exit 0', result: {}, ms: 900, session_id: 's1' })
    expect(slice('s1').activity[0].status).toBe('done')
    expect(slice('s1').activity[0].ms).toBe(900)
    expect(slice('s1').messages.some((m) => m.role === 'tool' && m.ms === 900)).toBe(true)
  })

  it('captures a browser result url onto the tool message (shown on its own line)', () => {
    h({ type: 'tool_call_start', id: 'b1', tool: 'browser', args_raw: '{"action":"navigate","url":"https://x.dk"}', session_id: 's1' })
    h({ type: 'tool_call_result', id: 'b1', tool: 'browser', ok: true, summary: 'Title',
       result: { url: 'https://x.dk/cases', title: 'Title' }, ms: 100, session_id: 's1' })
    const row = slice('s1').messages.find((m) => m.role === 'tool' && m.refId === 'b1')
    expect(row?.url).toBe('https://x.dk/cases')
  })

  it('stamps live activity rows with a timestamp', () => {
    h({ type: 'tool_call_start', id: 'c2', tool: 'shell', args_raw: '{}', session_id: 's1' })
    const row = slice('s1').activity.find((r) => r.id === 'c2')
    expect(typeof row?.at).toBe('number')
  })

  it('parses DB created_at (UTC) into an epoch timestamp for loaded history', () => {
    useSessionState.getState().ensureHistory('s9', [
      { role: 'user', content: 'hi', created_at: '2026-06-14 18:00:00' },
    ])
    const msg = slice('s9').messages[0]
    expect(msg.at).toBe(Date.parse('2026-06-14T18:00:00Z'))
  })

  it('plan tool feeds the plan, not the inline log', () => {
    h({ type: 'tool_call_start', id: 'p1', tool: 'plan', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_result', id: 'p1', tool: 'plan', ok: true, summary: '', result: { steps: [{ text: 'a', status: 'active' }] }, session_id: 's1' })
    expect(slice('s1').plan).toHaveLength(1)
    expect(slice('s1').messages.some((m) => m.role === 'tool')).toBe(false)
  })

  it('streams reasoning live, then attaches it to the finished answer', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'thinking ', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'hard...', session_id: 's1' })
    // reasoning streams separately from the answer draft
    expect(slice('s1').reasoningDraft).toBe('thinking hard...')
    expect(slice('s1').draft).toBe('')
    h({ type: 'assistant_message_complete', content: 'the answer', session_id: 's1' })
    const last = slice('s1').messages.at(-1)
    expect(last?.content).toBe('the answer')
    expect(last?.reasoning).toBe('thinking hard...') // preserved on the message
    expect(slice('s1').reasoningDraft).toBe('') // live draft cleared
  })

  it('ensureHistory does not clobber live messages', () => {
    useSessionState.getState().addUserMessage('s1', 'live message')
    useSessionState.getState().ensureHistory('s1', [{ role: 'user', content: 'old from db' }])
    expect(slice('s1').messages.map((m) => m.content)).toEqual(['live message'])
    expect(slice('s1').loaded).toBe(true)
  })

  it('ensureHistory fills an empty (unloaded) session from db', () => {
    useSessionState.getState().ensureHistory('s9', [
      { role: 'user', content: 'q' },
      { role: 'assistant', content: 'a' },
    ])
    expect(slice('s9').messages.map((m) => m.role)).toEqual(['user', 'assistant'])
  })

  it('rehydrate rebuilds the full rich view (thoughts, tool rows, reasoning, plan) from the timeline', () => {
    useSessionState.getState().rehydrate('s7', [
      { kind: 'message', role: 'user', content: 'fix det' },
      { kind: 'message', role: 'thought', content: 'jeg kører en test' },
      { kind: 'tool', id: 't1', tool: 'shell', args_json: '{"command":"pytest"}', ok: 1,
        summary: '📷 3 passed', ms: 1200, has_screenshot: 1, result_json: '{"ok":true}' },
      { kind: 'tool', id: 'p1', tool: 'plan', ok: 1, result_json: '{"steps":[{"text":"a","status":"done"}]}' },
      { kind: 'message', role: 'note', content: '🔍 Verificerer…' },
      { kind: 'message', role: 'assistant', content: 'Færdig', reasoning: 'min CoT' },
    ])
    const s = slice('s7')
    expect(s.messages.map((m) => m.role)).toEqual(['user', 'thought', 'tool', 'note', 'assistant'])
    const tool = s.messages.find((m) => m.role === 'tool')!
    expect(tool.summary).toBe('📷 3 passed')
    expect(tool.status).toBe('done')
    expect((tool.result as any)?.ok).toBe(true)
    expect(s.messages.find((m) => m.role === 'assistant')?.reasoning).toBe('min CoT')
    // the plan tool feeds the plan card, not the inline log
    expect(s.plan).toEqual([{ text: 'a', status: 'done' }])
    expect(s.activity.map((r) => r.tool)).toEqual(['shell'])  // plan excluded from activity too
    expect(s.loaded).toBe(true)
  })

  // The live path already sets playbook from DelegationStarted's own field
  // (`...(e.playbook ? { playbook: e.playbook } : {})`); a reload used to lose it because the
  // TimelineItem the server sends back for a delegation row had no playbook field to read.
  it('rehydrate carries a delegation\'s playbook through, and omits it when the server sent none', () => {
    useSessionState.getState().rehydrate('s8', [
      { kind: 'delegation', id: 'd1', task: 'check the diff', title: 'Review the diff',
        status: 'done', playbook: 'review' },
      { kind: 'delegation', id: 'd2', task: 'a plain one', title: 'Sub-agent', status: 'done' },
    ])
    const s = slice('s8')
    const withPlaybook = s.messages.find((m) => m.refId === 'd1')!
    const withoutPlaybook = s.messages.find((m) => m.refId === 'd2')!
    expect(withPlaybook.playbook).toBe('review')
    expect('playbook' in withoutPlaybook).toBe(false)
  })

  it('rehydrate does not clobber a live (populated) session: the history goes in front of it', () => {
    useSessionState.getState().addUserMessage('s1', 'live')
    useSessionState.getState().rehydrate('s1', [{ kind: 'message', role: 'user', content: 'from db' }])
    expect(slice('s1').messages.map((m) => m.content)).toEqual(['from db', 'live'])
    // Loaded now: a second answer (switching back to it) adds nothing.
    useSessionState.getState().rehydrate('s1', [{ kind: 'message', role: 'user', content: 'from db' }])
    expect(slice('s1').messages.map((m) => m.content)).toEqual(['from db', 'live'])
  })
})

describe('cockpit store (activity_phase + cockpitLog)', () => {
  it('activity_phase sets the current activity and pushes a phase header to cockpitLog', () => {
    h({ type: 'activity_phase', phase: 'decompose', title: 'Breaking down task', model: 'qwen3', node_id: 'n1', session_id: 's1' })
    const s = slice('s1')
    expect(s.currentActivity).toEqual({ phase: 'decompose', title: 'Breaking down task', model: 'qwen3', node_id: 'n1', workerBefore: '' })
    expect(s.cockpitLog).toHaveLength(1)
    expect(s.cockpitLog[0]).toMatchObject({ kind: 'phase', phase: 'decompose', title: 'Breaking down task', model: 'qwen3' })
  })

  it('activity_phase keeps the leaves running at the same time; none leaves the activity as before', () => {
    h({ type: 'activity_phase', phase: 'execute', title: 'Task b', model: 'm', node_id: 'b', running: ['Task a'], session_id: 's1' })
    expect(slice('s1').currentActivity?.running).toEqual(['Task a'])
    h({ type: 'activity_phase', phase: 'verify', title: 'Task a', model: 'm', node_id: 'a', running: [], session_id: 's1' })
    expect(slice('s1').currentActivity).toEqual({ phase: 'verify', title: 'Task a', model: 'm', node_id: 'a', workerBefore: '' })
  })

  it('reasoning_token appends to cockpitLog under the current phase (coalesces)', () => {
    h({ type: 'activity_phase', phase: 'execute', title: 'Executing', model: 'm', node_id: 'n2', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'think ', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'more', session_id: 's1' })
    const s = slice('s1')
    // phase header + one reasoning entry (coalesced)
    expect(s.cockpitLog).toHaveLength(2)
    expect(s.cockpitLog[1]).toMatchObject({ kind: 'reasoning', text: 'think more' })
    // existing chat handling must still work
    expect(s.reasoningDraft).toBe('think more')
  })

  it('assistant_token appends to cockpitLog under the current phase (coalesces)', () => {
    h({ type: 'activity_phase', phase: 'verify', title: 'Verifying', model: 'm', node_id: 'n3', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'hello ', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'world', session_id: 's1' })
    const s = slice('s1')
    expect(s.cockpitLog).toHaveLength(2)
    expect(s.cockpitLog[1]).toMatchObject({ kind: 'assistant', text: 'hello world' })
    // existing chat handling must still work
    expect(s.draft).toBe('hello world')
  })

  it('tool_call_start pushes a running tool entry; tool_call_result marks it done', () => {
    h({ type: 'activity_phase', phase: 'execute', title: 'Ex', model: 'm', node_id: 'n4', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'tc1', tool: 'shell', args_raw: '{}', session_id: 's1' })
    let s = slice('s1')
    expect(s.cockpitLog).toHaveLength(2)
    expect(s.cockpitLog[1]).toMatchObject({ kind: 'tool', id: 'tc1', tool: 'shell', status: 'running' })
    h({ type: 'tool_call_result', id: 'tc1', tool: 'shell', ok: true, summary: 'exit 0', result: {}, ms: 500, session_id: 's1' })
    s = slice('s1')
    expect(s.cockpitLog[1]).toMatchObject({ kind: 'tool', id: 'tc1', status: 'done', ms: 500, summary: 'exit 0' })
  })

  it('a new activity_phase starts a new section in the log (prior entries stay)', () => {
    h({ type: 'activity_phase', phase: 'decompose', title: 'Phase 1', model: 'm', node_id: 'n1', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'text', session_id: 's1' })
    h({ type: 'activity_phase', phase: 'execute', title: 'Phase 2', model: 'm', node_id: 'n2', session_id: 's1' })
    const s = slice('s1')
    // phase-1 header, assistant entry, phase-2 header
    expect(s.cockpitLog).toHaveLength(3)
    expect(s.cockpitLog[0]).toMatchObject({ kind: 'phase', phase: 'decompose' })
    expect(s.cockpitLog[2]).toMatchObject({ kind: 'phase', phase: 'execute' })
    expect(s.currentActivity?.phase).toBe('execute')
  })

  it('cockpitLog stays bounded at 200 entries', () => {
    h({ type: 'activity_phase', phase: 'execute', title: 'Ex', model: 'm', node_id: 'n', session_id: 's1' })
    for (let i = 0; i < 250; i++) {
      h({ type: 'tool_call_start', id: `t${i}`, tool: 'shell', args_raw: '{}', session_id: 's1' })
    }
    expect(slice('s1').cockpitLog.length).toBeLessThanOrEqual(200)
  })

  it('cockpitLog is ephemeral — rehydrate clears it', () => {
    h({ type: 'activity_phase', phase: 'decompose', title: 'X', model: 'm', node_id: 'n', session_id: 's3' })
    // session is not yet loaded, so rehydrate will overwrite
    useSessionState.getState().rehydrate('s3', [{ kind: 'message', role: 'user', content: 'hi' }])
    expect(slice('s3').cockpitLog).toHaveLength(0)
    expect(slice('s3').currentActivity).toBeNull()
  })

  it('cockpitLog tokens do not interfere with another session', () => {
    h({ type: 'activity_phase', phase: 'decompose', title: 'T', model: 'm', node_id: 'n', session_id: 'sA' })
    h({ type: 'assistant_token', delta: 'hi', session_id: 'sA' })
    expect(slice('sB').cockpitLog).toHaveLength(0)
  })

  it('run_started clears currentActivity and cockpitLog (stale cockpit fix)', () => {
    // Populate a cockpit with an activity and some log entries
    h({ type: 'activity_phase', phase: 'decompose', title: 'First run', model: 'm', node_id: 'n1', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'doing work', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'tc1', tool: 'shell', args_raw: '{}', session_id: 's1' })
    expect(slice('s1').currentActivity).not.toBeNull()
    expect(slice('s1').cockpitLog.length).toBeGreaterThan(0)
    // Re-run: run_started must reset the cockpit
    h({ type: 'run_started', task: 'Second run', session_id: 's1' })
    expect(slice('s1').currentActivity).toBeNull()
    expect(slice('s1').cockpitLog).toHaveLength(0)
  })

  it('cockpitLog entries have stable monotonic logId (Fix 2 — stable React keys)', () => {
    h({ type: 'activity_phase', phase: 'execute', title: 'Ex', model: 'm', node_id: 'n1', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'a', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'b', session_id: 's1' })  // coalesced — same entry
    h({ type: 'reasoning_token', delta: 'thinking', session_id: 's1' })
    const s = slice('s1')
    // Every entry must have a numeric logId
    for (const entry of s.cockpitLog) {
      expect(typeof entry.logId).toBe('number')
    }
    // Coalesced assistant tokens keep the same logId
    const assistantEntries = s.cockpitLog.filter((e) => e.kind === 'assistant')
    expect(assistantEntries).toHaveLength(1)
    // All logIds in the log are unique
    const ids = s.cockpitLog.map((e) => e.logId)
    expect(new Set(ids).size).toBe(ids.length)
  })
})

describe('cockpit survives sub-agent run boundaries (the "Waiting for activity/output" bug)', () => {
  it('a delegation-tagged run_started does NOT wipe currentActivity/cockpitLog', () => {
    // Exact plan-run sequence per leaf: activity_phase → leaf run_started (delegation) → tokens.
    h({ type: 'activity_phase', phase: 'execute', title: 'Build world', model: 'm', node_id: 'n1', session_id: 's1' })
    h({ type: 'run_started', task: 'leaf', session_id: 's1', delegation_id: 'd1' })   // sub-agent boundary
    h({ type: 'assistant_token', delta: 'writing world.js', session_id: 's1' })
    const s = slice('s1')
    expect(s.currentActivity?.title).toBe('Build world')                 // not wiped by the leaf run_started
    expect(s.cockpitLog.some((e) => e.kind === 'assistant' && e.text.includes('writing world.js'))).toBe(true)
  })

  it('a top-level run_started (no delegation_id) DOES reset the cockpit', () => {
    h({ type: 'activity_phase', phase: 'execute', title: 'Old', model: 'm', node_id: 'n0', session_id: 's1' })
    h({ type: 'run_started', task: 'fresh run', session_id: 's1' })       // main run → fresh cockpit
    const s = slice('s1')
    expect(s.currentActivity).toBeNull()
    expect(s.cockpitLog).toHaveLength(0)
  })

  it('a delegation-tagged run_finished does NOT flip the main running flag off', () => {
    h({ type: 'run_started', task: 'plan', session_id: 's1' })            // main run → running
    h({ type: 'run_finished', session_id: 's1', delegation_id: 'd1' })    // a leaf finishing
    expect(slice('s1').running).toBe(true)                                // still running
    h({ type: 'run_finished', session_id: 's1' })                        // the plan itself finishing
    expect(slice('s1').running).toBe(false)
  })
})

describe('loop circuit-breaker: loopProgress slice field', () => {
  it('starts as null', () => {
    expect(slice('s1').loopProgress).toBeNull()
  })

  it('loop_progress with count > 0 sets loopProgress', () => {
    h({ type: 'loop_progress', count: 3, limit: 5, session_id: 's1' })
    expect(slice('s1').loopProgress).toEqual({ count: 3, limit: 5 })
  })

  it('loop_progress with count === 0 keeps loopProgress null', () => {
    h({ type: 'loop_progress', count: 0, limit: 5, session_id: 's1' })
    expect(slice('s1').loopProgress).toBeNull()
  })

  it('loop_progress count 0 after non-zero resets to null (progress resumed)', () => {
    h({ type: 'loop_progress', count: 3, limit: 5, session_id: 's1' })
    h({ type: 'loop_progress', count: 0, limit: 5, session_id: 's1' })
    expect(slice('s1').loopProgress).toBeNull()
  })

  it('loop_progress at the limit sets loopProgress to the limit', () => {
    h({ type: 'loop_progress', count: 5, limit: 5, session_id: 's1' })
    expect(slice('s1').loopProgress).toEqual({ count: 5, limit: 5 })
  })

  it('run_started clears loopProgress', () => {
    h({ type: 'loop_progress', count: 3, limit: 5, session_id: 's1' })
    h({ type: 'run_started', task: 'retry', session_id: 's1' })
    expect(slice('s1').loopProgress).toBeNull()
  })

  it('run_finished clears loopProgress', () => {
    h({ type: 'loop_progress', count: 4, limit: 5, session_id: 's1' })
    h({ type: 'run_finished', session_id: 's1' })
    expect(slice('s1').loopProgress).toBeNull()
  })

  it('loop_progress events are session-scoped (does not bleed to another session)', () => {
    h({ type: 'loop_progress', count: 2, limit: 5, session_id: 's1' })
    expect(slice('s2').loopProgress).toBeNull()
  })
})

describe('internal assistant_message_complete (STUCK sentinel) is never rendered', () => {
  it('an internal message adds NO message but still clears the drafts', () => {
    h({ type: 'assistant_token', delta: 'partial', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'thinking', session_id: 's1' })
    h({ type: 'assistant_message_complete', content: '⟂STUCK⟂ stuck', internal: true, session_id: 's1' })
    expect(slice('s1').messages).toEqual([])      // the raw sentinel is NOT shown
    expect(slice('s1').draft).toBe('')            // the turn still ended → drafts cleared
    expect(slice('s1').reasoningDraft).toBe('')
  })

  it('a normal (non-internal) message is still rendered', () => {
    h({ type: 'assistant_message_complete', content: 'the answer', session_id: 's1' })
    expect(slice('s1').messages.map((m) => m.content)).toEqual(['the answer'])
  })
})

describe('file-activity model (files write capture)', () => {
  const write = (id: string, path: string, content: string) => h({
    type: 'tool_call_start', id, tool: 'files',
    args_raw: JSON.stringify({ action: 'write', path, content }), session_id: 's1',
  })
  const result = (id: string, ok: boolean) => h({
    type: 'tool_call_result', id, tool: 'files', ok, summary: '', result: {}, ms: 5, session_id: 's1',
  })

  it('captures a write as a FileWrite row with folder/name/bytes, status writing', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    write('c1', 'src/game/world.js', 'hello world')
    const f = slice('s1').files[0]
    expect(f.path).toBe('src/game/world.js')
    expect(f.folder).toBe('src/game')
    expect(f.name).toBe('world.js')
    expect(f.content).toBe('hello world')
    expect(f.bytes).toBe(11)          // ASCII → 11 bytes
    expect(f.status).toBe('writing')
    expect(typeof f.at).toBe('number')
  })

  it('derives bytes as UTF-8 length (multi-byte char counts as >1)', () => {
    write('c1', 'a.txt', 'é')          // U+00E9 → 2 bytes in UTF-8
    expect(slice('s1').files[0].bytes).toBe(2)
  })

  it('flips writing → done on an ok result', () => {
    write('c1', 'a.js', 'x')
    result('c1', true)
    expect(slice('s1').files[0].status).toBe('done')
  })

  it('flips writing → error on a failed result', () => {
    write('c1', 'a.js', 'x')
    result('c1', false)
    expect(slice('s1').files[0].status).toBe('error')
  })

  it('ignores non-write file ops (read/list have no content)', () => {
    h({ type: 'tool_call_start', id: 'r1', tool: 'files',
        args_raw: JSON.stringify({ action: 'read', path: 'a.js' }), session_id: 's1' })
    h({ type: 'tool_call_start', id: 'l1', tool: 'files',
        args_raw: JSON.stringify({ action: 'list', path: 'src' }), session_id: 's1' })
    expect(slice('s1').files).toHaveLength(0)
  })

  it('ignores an edit action even with a stray string content field', () => {
    h({ type: 'tool_call_start', id: 'e1', tool: 'files',
        args_raw: JSON.stringify({ action: 'edit', path: 'a.js', content: 'stray payload' }), session_id: 's1' })
    expect(slice('s1').files).toHaveLength(0)
  })

  it('captures an append action with string content as a real write', () => {
    h({ type: 'tool_call_start', id: 'a1', tool: 'files',
        args_raw: JSON.stringify({ action: 'append', path: 'log.txt', content: 'more' }), session_id: 's1' })
    const f = slice('s1').files[0]
    expect(f.path).toBe('log.txt')
    expect(f.content).toBe('more')
  })

  it('ignores a non-files tool', () => {
    h({ type: 'tool_call_start', id: 's1c', tool: 'shell', args_raw: '{}', session_id: 's1' })
    expect(slice('s1').files).toHaveLength(0)
  })

  it('never throws on malformed args_raw — the row is simply skipped', () => {
    expect(() => h({ type: 'tool_call_start', id: 'bad', tool: 'files',
      args_raw: 'not json {{{', session_id: 's1' })).not.toThrow()
    expect(slice('s1').files).toHaveLength(0)
  })

  it('keeps files in write order across multiple writes', () => {
    write('c1', 'a/one.js', '1')
    write('c2', 'b/two.js', '22')
    write('c3', 'a/three.js', '333')
    expect(slice('s1').files.map((f) => f.name)).toEqual(['one.js', 'two.js', 'three.js'])
  })

  it('resets files on a top-level run_started (no stale files)', () => {
    write('c1', 'a.js', 'x')
    expect(slice('s1').files).toHaveLength(1)
    h({ type: 'run_started', task: 'fresh', session_id: 's1' })
    expect(slice('s1').files).toHaveLength(0)
  })

  it('resets files on a new delegation run_started (per-task)', () => {
    write('c1', 'a.js', 'x')
    h({ type: 'run_started', task: 'leaf', session_id: 's1', delegation_id: 'd1' })
    expect(slice('s1').files).toHaveLength(0)
  })

  it('is session-scoped (a write in s1 does not appear in s2)', () => {
    write('c1', 'a.js', 'x')
    expect(slice('s2').files).toHaveLength(0)
  })

  it('fileCounts returns count + summed bytes', () => {
    write('c1', 'a.js', 'ab')     // 2
    write('c2', 'b.js', 'cde')    // 3
    expect(fileCounts(slice('s1').files)).toEqual({ count: 2, bytes: 5 })
  })
})

describe('stream ticker buffer', () => {
  it('appends assistant + reasoning deltas to streamBuffer', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'think ', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'write world.js', session_id: 's1' })
    expect(slice('s1').streamBuffer).toBe('think write world.js')
  })

  it('resets streamBuffer on a top-level run_started', () => {
    h({ type: 'assistant_token', delta: 'stale', session_id: 's1' })
    h({ type: 'run_started', task: 'fresh', session_id: 's1' })
    expect(slice('s1').streamBuffer).toBe('')
  })

  it('resets streamBuffer on a new activity_phase (per task)', () => {
    h({ type: 'assistant_token', delta: 'task-1 tokens', session_id: 's1' })
    h({ type: 'activity_phase', phase: 'execute', title: 'Task 2', model: 'm', node_id: 'n2', session_id: 's1' })
    expect(slice('s1').streamBuffer).toBe('')
  })

  it('caps streamBuffer length (keeps the tail)', () => {
    h({ type: 'assistant_token', delta: 'a'.repeat(5000), session_id: 's1' })
    expect(slice('s1').streamBuffer.length).toBeLessThanOrEqual(4000)
    expect(slice('s1').streamBuffer.endsWith('a')).toBe(true)
  })

  it('stops claiming a plan step is running once the run has ended', () => {
    // The agent lays out its plan with the `plan` tool and is meant to call it again to tick items
    // off. When a run ends without that — it timed out, errored, or simply went and did the work
    // directly — the card kept showing a play icon on step 1 of 7 forever. Observed on a real
    // session that had FINISHED, with findings delivered: the work was fine and the UI said
    // otherwise, which reads as a hang.
    h({ type: 'run_started', task: 'review', session_id: 's1' })
    h({ type: 'tool_call_result', tool: 'plan', session_id: 's1',
        result: { steps: [ { text: 'one', status: 'done' },
                           { text: 'two', status: 'active' },
                           { text: 'three', status: 'pending' } ] } } as any)
    expect(slice('s1').plan[1].status).toBe('active')

    h({ type: 'run_finished', session_id: 's1' })
    expect(slice('s1').plan[1].status).toBe('stopped')
    expect(slice('s1').plan[0].status).toBe('done')     // what was finished stays finished
    expect(slice('s1').plan[2].status).toBe('pending')  // untouched steps are not invented as done
  })

  it('a sub-agent finishing does not stop the plan', () => {
    // Delegated work reports run_finished with a delegation_id. Settling the plan on that would
    // freeze it the moment the first sub-agent returned, mid-plan.
    h({ type: 'run_started', task: 'review', session_id: 's1' })
    h({ type: 'tool_call_result', tool: 'plan', session_id: 's1',
        result: { steps: [ { text: 'one', status: 'active' } ] } } as any)
    h({ type: 'run_finished', session_id: 's1', delegation_id: 'd1' } as any)
    expect(slice('s1').plan[0].status).toBe('active')
  })
})

describe("the conversation's checklist card is the conversation's own", () => {
  // During a plan run the card above the conversation read "Step 3 of 5" with whatever the current
  // sub-agent had listed for itself. It looked like the plan; it was one sub-agent's to-do list.
  const h = (e: any) => useSessionState.getState().handleEvent({ ...e, session_id: 'cc1' })
  const steps = [{ text: 'Integrate FSM into main.js', status: 'active' }]

  it("a sub-agent's checklist does not become the card", () => {
    h({ type: 'tool_call_start', id: 'k1', tool: 'checklist', args_raw: '{}', delegation_id: 'd1' })
    h({ type: 'tool_call_result', id: 'k1', tool: 'checklist', ok: true, summary: '0/1 steps',
        result: { steps }, ms: 1, delegation_id: 'd1' })
    const s = useSessionState.getState().get('cc1')
    expect(s.plan).toEqual([])
    expect(s.activity.some((r) => r.id === 'k1')).toBe(true)   // it is one of that sub-agent's steps
  })

  it("the conversation's own checklist is, under its new name and its old one", () => {
    for (const tool of ['checklist', 'plan']) {
      useSessionState.setState({ slices: {} })
      h({ type: 'tool_call_start', id: 'k2', tool, args_raw: '{}' })
      h({ type: 'tool_call_result', id: 'k2', tool, ok: true, summary: '', result: { steps }, ms: 1 })
      expect(useSessionState.getState().get('cc1').plan).toEqual(steps)
    }
  })
})

describe('tool call progress', () => {
  it('updates the running row of that call, and only it', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'c1', tool: 'image', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'c2', tool: 'shell', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_progress', id: 'c1', tool: 'image', text: 'step 12/40', session_id: 's1' })
    const rows = slice('s1').messages.filter((m) => m.role === 'tool')
    expect(rows.find((m) => m.refId === 'c1')?.progress).toBe('step 12/40')
    expect(rows.find((m) => m.refId === 'c2')?.progress).toBeUndefined()
  })

  it('a progress event for a finished call changes nothing', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'c1', tool: 'image', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_result', id: 'c1', tool: 'image', ok: true, summary: 'ok', result: {}, ms: 5, session_id: 's1' })
    h({ type: 'tool_call_progress', id: 'c1', tool: 'image', text: 'step 40/40', session_id: 's1' })
    expect(slice('s1').messages.find((m) => m.refId === 'c1')?.progress).toBeUndefined()
  })

  it('a delegate that has not begun is marked waiting, and its result ends the wait', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'r', tool: 'delegate', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_progress', id: 'r', tool: 'delegate', text: 'waiting for: Fix the login', waiting: true, session_id: 's1' })
    const row = () => slice('s1').messages.find((m) => m.refId === 'r')!
    expect(row()).toMatchObject({ status: 'running', waiting: true, progress: 'waiting for: Fix the login' })
    h({ type: 'tool_call_result', id: 'r', tool: 'delegate', ok: true, summary: 'started in the background', result: { status: 'started' }, ms: 0, session_id: 's1' })
    expect(row().status).toBe('done')
    expect(row().waiting).toBeFalsy()
  })

  it('ordinary progress never marks a row waiting', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'c1', tool: 'image', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_progress', id: 'c1', tool: 'image', text: 'step 1/40', session_id: 's1' })
    expect(slice('s1').messages.find((m) => m.refId === 'c1')?.waiting).toBeFalsy()
  })

  it('ignores a progress event carrying a delegation_id, even with a matching orchestrator row id', () => {
    h({ type: 'run_started', task: 'x', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'call_0', tool: 'image', args_raw: '{}', session_id: 's1' })
    h({ type: 'tool_call_progress', id: 'call_0', tool: 'image', text: 'step 1/40', delegation_id: 'd1', session_id: 's1' })
    expect(slice('s1').messages.find((m) => m.refId === 'call_0')?.progress).toBeUndefined()
  })
})

describe('programs a run left running', () => {
  const procs = [{ pid: 10907, name: 'RelicCardinal.exe' }]

  it('arrives as a card and takes the answer in place', () => {
    h({ type: 'left_running', id: 'm1', run: 'r1', processes: procs, session_id: 's1' })
    const card = slice('s1').messages.at(-1)!
    expect(card).toMatchObject({ role: 'left_running', refId: 'm1', procs, leftState: 'open' })
    const result = { stopped: [10907], gone: [], kept: [], failed: [] }
    h({ type: 'left_running_update', id: 'm1', state: 'stopped', result, session_id: 's1' })
    expect(slice('s1').messages.at(-1)).toMatchObject({ leftState: 'stopped', leftResult: result })
  })

  it('comes back from the server with its answer', () => {
    useSessionState.getState().rehydrate('s3', [
      { kind: 'message', id: 'm2', role: 'left_running',
        content: JSON.stringify({ run: 'r2', processes: procs, state: 'kept' }) },
    ] as any)
    expect(slice('s3').messages).toMatchObject([{ role: 'left_running', refId: 'm2', procs, leftState: 'kept' }])
  })
})

// "GLM-5.3-Flash thinking… 268s", climbing, on a session that had finished: the run answered, then the
// engine's second opinion ran as a judge — its run_started carries a delegation_id and turned
// `running` on, its run_finished (delegated) settles nothing, and only a TOP-LEVEL run_finished ever
// turned it off. The terminal session_status that followed did not. Now it does.
describe('the session is no longer running when the server says so', () => {
  it('a judge that ran after the run ended does not leave "thinking…" on', () => {
    h({ type: 'session_status', status: 'running', session_id: 's1' })
    h({ type: 'run_started', task: 'answer it', session_id: 's1' })
    h({ type: 'assistant_message_complete', content: 'The answer.', session_id: 's1' })
    h({ type: 'run_finished', session_id: 's1' })
    expect(slice('s1').running).toBe(false)
    // the second opinion: its own delegated run, after the run's end
    h({ type: 'run_started', task: 'review', delegation_id: 'so1', session_id: 's1' })
    expect(slice('s1').running).toBe(true)          // what the bug was: nothing turned this off
    h({ type: 'reasoning_token', delta: 'checking', delegation_id: 'so1', session_id: 's1' })
    h({ type: 'run_finished', delegation_id: 'so1', session_id: 's1' })
    h({ type: 'session_status', status: 'done', session_id: 's1' })
    const s = slice('s1')
    expect(s.running).toBe(false)
    expect(s.draft).toBe('')
    expect(s.reasoningDraft).toBe('')
    expect(s.subagentReasoning?.so1).toBeUndefined()
    expect(s.workingSince).toBe(0)
    expect(s.messages.filter((m) => m.role === 'assistant').map((m) => m.content)).toEqual(['The answer.'])
  })

  it('error and stopped end it too, and a draft left mid-stream is cleared', () => {
    for (const status of ['error', 'stopped', 'blocked']) {
      useSessionState.setState({ slices: {} })
      h({ type: 'run_started', task: 'x', session_id: 's1' })
      h({ type: 'assistant_token', delta: 'half a sen', session_id: 's1' })
      h({ type: 'reasoning_token', delta: 'hmm', session_id: 's1' })
      h({ type: 'session_status', status, session_id: 's1' })
      expect(slice('s1')).toMatchObject({ running: false, draft: '', reasoningDraft: '' })
    }
  })

  it("a plan run's sub-agents while the session is running leave it running", () => {
    h({ type: 'session_status', status: 'running', session_id: 's1' })
    h({ type: 'run_started', task: 'Execute the plan.', session_id: 's1' })
    h({ type: 'delegation_started', id: 'd1', employee: '', role: '', task: 'T1', parent_delegation_id: null, session_id: 's1' })
    h({ type: 'run_started', task: 'T1', delegation_id: 'd1', session_id: 's1' })
    h({ type: 'run_finished', delegation_id: 'd1', session_id: 's1' })
    h({ type: 'delegation_complete', id: 'd1', ok: true, result: 'done', status: 'done', session_id: 's1' })
    h({ type: 'session_status', status: 'running', session_id: 's1' })   // said again mid-work
    h({ type: 'run_started', task: 'T2', delegation_id: 'd2', session_id: 's1' })
    expect(slice('s1').running).toBe(true)
  })

  it('a nudge run (run_finished → run_started, no status between) still reads as running', () => {
    h({ type: 'session_status', status: 'running', session_id: 's1' })
    h({ type: 'run_started', task: 'build it', session_id: 's1' })
    h({ type: 'run_finished', session_id: 's1' })
    h({ type: 'run_started', task: '[Glyph · plan_missing]', session_id: 's1' })
    expect(slice('s1').running).toBe(true)
  })

  it('queued is not thinking: the engine says it only for a session whose run is not going', () => {
    h({ type: 'run_started', task: 'round 1', session_id: 's1' })
    h({ type: 'run_started', task: 'late judge', delegation_id: 'j1', session_id: 's1' })
    h({ type: 'session_status', status: 'queued', session_id: 's1' })
    expect(slice('s1').running).toBe(false)
  })

  it('paused stops the thinking but keeps the clock — the same work, resting', () => {
    h({ type: 'session_status', status: 'running', session_id: 's1' })
    const since = slice('s1').workingSince
    h({ type: 'run_started', task: 'phase', delegation_id: 'd1', session_id: 's1' })
    h({ type: 'session_status', status: 'paused', session_id: 's1' })
    expect(slice('s1').running).toBe(false)
    expect(slice('s1').workingSince).toBe(since)
  })
})

describe('a background sub-agent streams beside the orchestrator', () => {
  it('a background sub-agent\'s steps do not turn the streaming answer into thoughts', () => {
    h({ type: 'run_started', task: 't', session_id: 's1' })
    const parts = ['Når ', 'rapporten ', 'kommer ', '**tilbage**', ', verificerer jeg.']
    parts.forEach((d, i) => {
      h({ type: 'assistant_token', delta: d, session_id: 's1' })
      h({ type: 'tool_call_start', id: `sub${i}`, tool: 'shell', args_raw: '{}', delegation_id: 'd1', session_id: 's1' })
    })
    expect(slice('s1').messages.filter((m) => m.role === 'thought')).toHaveLength(0)
    expect(slice('s1').draft).toBe(parts.join(''))
    h({ type: 'assistant_message_complete', content: parts.join(''), session_id: 's1' })
    expect(slice('s1').messages.filter((m) => m.content === parts.join(''))).toHaveLength(1)
  })

  it('the orchestrator\'s own step still keeps its narration as one thought', () => {
    h({ type: 'assistant_token', delta: 'Checking the tests.', session_id: 's1' })
    h({ type: 'tool_call_start', id: 'c1', tool: 'shell', args_raw: '{}', session_id: 's1' })
    expect(slice('s1').messages.filter((m) => m.role === 'thought').map((m) => m.content)).toEqual(['Checking the tests.'])
    expect(slice('s1').draft).toBe('')
  })
})

describe('a sub-agent\'s run boundaries leave the orchestrator\'s live answer alone', () => {
  const streaming = () => {
    h({ type: 'run_started', task: 't', session_id: 's1' })
    h({ type: 'reasoning_token', delta: 'Weighing it. ', session_id: 's1' })
    h({ type: 'assistant_token', delta: 'Half of my answer ', session_id: 's1' })
  }
  it.each([
    ['its run starting', { type: 'run_started', task: 'sub', delegation_id: 'd1' }],
    ['its final message', { type: 'assistant_message_complete', content: 'the report', delegation_id: 'd1' }],
    ['its run finishing', { type: 'run_finished', delegation_id: 'd1' }],
  ])('%s', (_, ev) => {
    streaming()
    h({ ...ev, session_id: 's1' })
    expect(slice('s1').draft).toBe('Half of my answer ')
    expect(slice('s1').reasoningDraft).toBe('Weighing it. ')
  })

  it('a sub-agent on another model does not overwrite the orchestrator model label or task', () => {
    h({ type: 'run_started', task: 'Build milestone 1', model: 'GLM-5.3-Flash-2.5bpw', session_id: 's1' })
    h({ type: 'run_started', task: 'Implement player.ts', model: 'Qwen4-35B-A3B', delegation_id: 'd1', session_id: 's1' })
    h({ type: 'run_finished', delegation_id: 'd1', session_id: 's1' })
    expect(slice('s1').model).toBe('GLM-5.3-Flash-2.5bpw')
    expect(slice('s1').currentTask).toBe('Build milestone 1')
  })
})
