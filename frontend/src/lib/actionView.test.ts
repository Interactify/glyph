import { describe, it, expect } from 'vitest'
import { actionLabel, actionView, foldedLine, type ActionView } from './actionView'

const labels = (v: ActionView) => v.blocks.map((b) => b.label)
const block = (v: ActionView, label: string) => v.blocks.find((b) => b.label === label)?.text
const notes = (v: ActionView) => v.notes.map((n) => n.text).join(' | ')

describe('a shell action, opened', () => {
  it('shows the command as written, how it ended, and both streams', () => {
    const v = actionView({
      tool: 'shell', status: 'error',
      args: JSON.stringify({ command: 'cd ~/web/app && node scripts/build.mjs\necho done' }),
      result: { ok: false, exit_code: 1, stdout: 'building…', stderr: 'BUILD FAILED: got 81', truncated: false, timed_out: false },
    })
    expect(block(v, 'Command')).toBe('cd ~/web/app && node scripts/build.mjs\necho done')   // not escaped JSON
    expect(block(v, 'Output')).toBe('building…')
    expect(block(v, 'Error output (stderr)')).toBe('BUILD FAILED: got 81')
    expect(notes(v)).toContain('exit 1')
  })

  it('says a refused command did not run, instead of showing it as if it had', () => {
    const v = actionView({
      tool: 'shell', status: 'error', args: '{"command":"npm run dev &"}',
      result: { ok: false, exit_code: null, stdout: '', stderr: 'This command backgrounds a process', denied: true },
    })
    expect(notes(v)).toContain('Did not run')
    expect(notes(v)).not.toContain('exit')
    expect(block(v, 'Why')).toContain('backgrounds a process')
  })

  it('says a timeout is a timeout, a shortened output is shortened, and a silent command is silent', () => {
    const timedOut = actionView({ tool: 'shell', status: 'error', args: '{"command":"sleep 999"}',
      result: { ok: false, exit_code: -9, stdout: '', stderr: '', timed_out: true, truncated: true } })
    expect(notes(timedOut)).toContain('Timed out')
    expect(notes(timedOut)).toContain('shortened')
    const quiet = actionView({ tool: 'shell', status: 'done', args: '{"command":"true"}',
      result: { ok: true, exit_code: 0, stdout: '', stderr: '' } })
    expect(block(quiet, 'Output')).toBe('(no output)')
    const outer = actionView({ tool: 'shell', status: 'error', args: '{"command":"npm test"}',
      result: { ok: false, error: "tool 'shell' timed out after 180s" } })
    expect(block(outer, 'Error')).toContain('timed out after 180s')
  })

  it('points a background process at where its output is', () => {
    const v = actionView({ tool: 'shell', status: 'done', args: '{"command":"npm run dev","background":true}',
      result: { ok: true, background: true, process_id: 'p1', pid: 4242, log_path: '/tmp/p1.log', hint: 'see Processes' } })
    expect(notes(v)).toContain('background')
    expect(block(v, 'Process')).toContain('pid: 4242')
  })

  it('while it runs, shows the command and says the result is still coming', () => {
    const v = actionView({ tool: 'shell', status: 'running', args: '{"command":"npm test"}' })
    expect(block(v, 'Command')).toBe('npm test')
    expect(notes(v)).toContain('Still running')
  })

  it('a step that never returned says so', () => {
    const v = actionView({ tool: 'shell', status: 'stopped', args: '{"command":"npm test"}' })
    expect(notes(v)).toContain('Stopped before it returned')
  })
})

describe('other actions, opened', () => {
  it('a file write shows the file and what was written; an edit what it replaced and the result', () => {
    const w = actionView({ tool: 'files', status: 'done', args: JSON.stringify({ action: 'write', path: 'src/app.js', content: 'const a = 1\n' }),
      result: { ok: true, path: '/p/src/app.js', action_done: 'write', unchanged: true } })
    expect(block(w, 'write — file')).toBe('src/app.js')
    expect(block(w, 'Content written')).toBe('const a = 1\n')
    expect(notes(w)).toContain('nothing changed')
    const e = actionView({ tool: 'files', status: 'done', args: JSON.stringify({ action: 'edit', path: 'a.js', find: 'x = 1', replace: 'x = 2' }),
      result: { ok: true, changed: '3: x = 2' } })
    expect(labels(e)).toEqual(['edit — file', 'Replaced', 'With', 'The changed lines, after the edit'])
    const r = actionView({ tool: 'read', status: 'done', args: '{"path":"a.js"}', result: { ok: true, content: 'hello' } })
    expect(block(r, 'Content')).toBe('hello')
  })

  it('a browser step shows its request, the address and the page text', () => {
    const v = actionView({ tool: 'browser', status: 'done', args: '{"action":"navigate","url":"http://localhost:5173"}',
      result: { ok: true, url: 'http://localhost:5173/', text: 'Welcome', count: 3 } })
    expect(block(v, 'Request')).toContain('url: http://localhost:5173')
    expect(block(v, 'Address')).toBe('http://localhost:5173/')
    expect(block(v, 'Page text')).toBe('Welcome')
    expect(block(v, 'Result')).toContain('"count": 3')
  })

  it('a search lists its hits readably', () => {
    const v = actionView({ tool: 'search', status: 'done', args: '{"query":"victoria 3 map"}',
      result: { ok: true, results: [{ title: 'Map', url: 'https://x.test/map', snippet: 'the map' }] } })
    expect(block(v, 'Query')).toBe('victoria 3 map')
    expect(block(v, 'Results (1)')).toBe('Map\nhttps://x.test/map\nthe map')
  })

  it('an MCP call names the tool, its arguments and what came back', () => {
    const gw = actionView({ tool: 'mcp_call', status: 'done',
      args: JSON.stringify({ server: 'fennara', tool: 'validate_scene', args: { path: 'res://main.tscn' } }),
      result: { ok: true, content: 'scene is valid' } })
    expect(block(gw, 'MCP tool')).toBe('fennara · validate_scene')
    expect(block(gw, 'Arguments')).toBe('path: res://main.tscn')
    expect(block(gw, 'Result')).toBe('scene is valid')
    const pinned = actionView({ tool: 'fennara_76360d0f__screenshot_scene', status: 'done', args: '{"scene":"main"}',
      result: { ok: true, content: 'saved' } })
    expect(block(pinned, 'Arguments')).toBe('scene: main')
  })

  it('a delegation shows the task and the report', () => {
    const v = actionView({ tool: 'delegate', status: 'done', args: '{"task":"Build the map"}', result: { ok: true, result: 'Done: map built' } })
    expect(block(v, 'Task')).toBe('Build the map')
    expect(block(v, 'Report')).toBe('Done: map built')
  })

  it('a background delegation says where it is instead of a bare done', () => {
    const v = actionView({ tool: 'delegate', status: 'done', args: '{"tasks":["Review the API"]}',
      result: { ok: true, background: true, status: 'queued', task: 'Review the API' } })
    expect(v.notes.map((n) => n.text)).toContain('Queued — starts when a slot frees')
    const w = actionView({ tool: 'delegate', status: 'done', args: '{"tasks":["Review"]}',
      result: { ok: true, background: true, status: 'waiting', waiting_for: 1 } })
    expect(w.notes.map((n) => n.text)).toContain('Waits for 1 writer to finish first')
  })

  it('a delegation recorded in the list shape shows its task too', () => {
    const v = actionView({ tool: 'delegate', status: 'done', args: '{"tasks":["Review the API"],"playbook":"review"}', result: { ok: true, result: 'ok' } })
    expect(block(v, 'Task')).toBe('Review the API')
    expect(actionLabel('delegate', '{"tasks":["Review the API"]}').what).toBe('Review the API')
  })

  it('arguments the model sent broken are still shown, as sent', () => {
    const v = actionView({ tool: 'shell', status: 'error', args: '{"command": "ls', result: { ok: false, error: 'bad JSON' } })
    expect(block(v, 'Arguments, as the model sent them')).toBe('{"command": "ls')
    expect(block(v, 'Error')).toBe('bad JSON')
  })
})

describe('the folded line of an action', () => {
  it('says what it is about, not only how it ended', () => {
    expect(actionLabel('shell', '{"command":"cd ~/web/app && node scripts/build.mjs | tee log"}', 'exit 0'))
      .toEqual({ name: 'shell', what: 'node scripts/build.mjs', ending: 'exit 0' })
    expect(actionLabel('shell', '{"command":"ssh builder@10.0.0.4 npm test"}', '12 passed').what).toBe('npm test')
    expect(actionLabel('files', '{"action":"write","path":"/p/src/components/App.tsx"}', 'ok').what).toBe('write components/App.tsx')
    expect(actionLabel('browser', '{"action":"navigate","url":"https://example.com/a"}', '').what).toBe('example.com/a')
    expect(actionLabel('fennara_76360d0f__validate_scene', '{}', 'valid')).toEqual({ name: 'validate_scene', what: '', ending: 'valid' })
  })
})


describe('what the review of the action view found', () => {
  it('a checklist step shows what that call did, and hides ticks saved from later calls', () => {
    const steps = [
      { text: 'Create git branch', status: 'done' }, { text: 'Add Post-Processing', status: 'done' },
      { text: 'Integrate post-processing', status: 'done' }, { text: 'Enhance terrain', status: 'active' },
    ]
    const aliased = actionView({ tool: 'checklist', status: 'done', args: '{"done":0}', result: { ok: true, steps, summary: '1/9 steps', active: 3 } })
    expect(block(aliased, 'Ticked off')).toBe('step 1 — Create git branch')
    expect(notes(aliased)).toContain('1/9 steps done after this call')
    expect(aliased.blocks.some((b) => b.text.includes('[x] Add Post-Processing'))).toBe(false)
    const honest = actionView({ tool: 'checklist', status: 'done', args: '{"done":2}', result: { ok: true, steps, summary: '3/9 steps', active: 3 } })
    expect(block(honest, 'Checklist after this call')).toContain('[x] Integrate post-processing')
    expect(block(honest, 'Checklist after this call')).toContain('[>] Enhance terrain')
    const set = actionView({ tool: 'checklist', status: 'running', args: '{"steps":["Run lint","Run tests"]}' })
    expect(block(set, 'Set the checklist')).toBe('1. Run lint\n2. Run tests')
  })

  it("an MCP gateway call's arguments are the ones it passed on, not an escaped copy", () => {
    const code = '@tool\nextends RefCounted\n\nfunc run(ctx) -> void:\n\tpass'
    const gw = actionView({ tool: 'mcp_call', status: 'done', args: JSON.stringify({ server: 'fennara:944ca7f7', tool: 'run_scene_edit_script', args: { code } }) })
    expect(block(gw, 'Arguments')).toBe(`code: ${code}`)
    const wrongKey = actionView({ tool: 'mcp_call', status: 'done', args: JSON.stringify({ server: 'fennara', tool: 'validate_scene', arguments: { path: 'res://main.tscn' } }) })
    expect(block(wrongKey, 'Arguments')).toBeUndefined()
    expect(block(wrongKey, 'Also sent (not passed to the tool)')).toContain('arguments')
  })

  it('a find says whether the words were found, and never labels the search words as page text', () => {
    const miss = actionView({ tool: 'browser', status: 'error', args: '{"action":"find","text":"Sign in"}',
      result: { ok: false, action_done: 'find', text: 'Sign in', count: 0, error: 'not on this page as visible text' } })
    expect(block(miss, 'Page text')).toBeUndefined()
    expect(notes(miss)).toContain('No match for “Sign in”')
    expect(block(miss, 'Error')).toContain('not on this page')
    const hit = actionView({ tool: 'browser', status: 'done', args: '{"action":"find","text":"Pricing"}',
      result: { ok: true, action_done: 'find', url: 'http://x.test/', text: 'Pricing', count: 3, match_index: 0, at: [1, 2], context: '… Pricing plans …', matches: ['a', 'b', 'c'] } })
    expect(block(hit, 'Found')).toBe('… Pricing plans …')
    expect(block(hit, 'Page text')).toBeUndefined()
    expect(notes(hit)).toContain('3 matches')
    const read = actionView({ tool: 'browser', status: 'done', args: '{"action":"read"}', result: { ok: true, url: 'http://x.test/', text: 'Hello world' } })
    expect(block(read, 'Page text')).toBe('Hello world')
  })

  it('a folded ending keeps the outcome and drops only an echo of the arguments', () => {
    expect(actionLabel('search', '{"query":"victoria 3 map"}', '🔎 victoria 3 map · 5 results').ending).toBe('5 results')
    expect(actionLabel('code_search', '{"pattern":"Skill|train"}', '🔍 Skill|train · 0 hits').ending).toBe('0 hits')
    expect(actionLabel('files', '{"action":"read","path":"tests/skills.test.ts"}', 'read tests/skills.test.ts (20382 chars)').ending).toBe('20382 chars')
    expect(actionLabel('files', '{"action":"read","path":"a.js"}', 'IsADirectoryError: a.js').ending).toBe('IsADirectoryError: a.js')
  })

  it('a search that came from a single engine, and a code search cut at its limit, say so', () => {
    const one = actionView({ tool: 'search', status: 'done', args: '{"query":"x"}', result: { ok: true, results: [{ title: 't' }], warning: 'These results come from brave alone' } })
    expect(one.notes.filter((n) => n.tone === 'warn').map((n) => n.text)).toEqual(['These results come from brave alone'])
    expect(one.blocks.some((b) => b.text.includes('brave alone'))).toBe(false)
    const cut = actionView({ tool: 'code_search', status: 'done', args: '{"pattern":"x"}', result: { ok: true, matches: [{ path: 'a', line: 1, text: 'x' }], truncated: true } })
    expect(notes(cut)).toContain('cut at the result limit')
    const whole = actionView({ tool: 'code_search', status: 'done', args: '{"pattern":"x"}', result: { ok: true, matches: [{ path: 'a', line: 1, text: 'x' }], truncated: false } })
    expect(notes(whole)).not.toContain('cut at')
  })
})


describe('what the recheck of the action view found', () => {
  it('a call folds to what it did, never to its raw arguments', () => {
    for (const [tool, a] of [['shell', '{"x":1}'], ['files', '{"x":1}'], ['browser', '{"x":1}'], ['search', '{"x":1}'],
                             ['code_search', '{"x":1}'], ['mcp_call', '{"x":1}'], ['anything', '{"x":1}']]) {
      expect(foldedLine(actionLabel(tool, a, 'something happened'), a).main).not.toBe(a)
    }
  })

  it('a tick outside the checklist says nothing was ticked', () => {
    const three = [{ text: 'a', status: 'active' }, { text: 'b', status: 'done' }, { text: 'c', status: 'done' }]
    const past = actionView({ tool: 'checklist', status: 'done', args: '{"done":3}', result: { ok: true, steps: three, summary: '2/3 steps' } })
    expect(block(past, 'Ticked off')).toBeUndefined()
    expect(notes(past)).toContain('Asked to tick step 4, but the checklist has 3 steps, so nothing was ticked')
    const none = actionView({ tool: 'checklist', status: 'done', args: '{"done":1}', result: { ok: true, steps: [], summary: '0/0 steps' } })
    expect(block(none, 'Ticked off')).toBeUndefined()
    expect(block(none, 'Checklist after this call')).toBeUndefined()
    expect(notes(none)).toContain('there was no checklist, so nothing was ticked')
    const neg = actionView({ tool: 'checklist', status: 'done', args: '{"done":-1}', result: { ok: true, steps: three.slice(0, 2), summary: '1/2 steps' } })
    expect(block(neg, 'Ticked off')).toBeUndefined()
    const fine = actionView({ tool: 'checklist', status: 'done', args: '{"steps":["a","b"],"done":1}', result: { ok: true, steps: [{ text: 'a', status: 'active' }, { text: 'b', status: 'done' }], summary: '1/2 steps' } })
    expect(block(fine, 'Ticked off')).toBe('step 2 — b')
    const asked = actionView({ tool: 'checklist', status: 'running', args: '{"done":2}' })
    expect(block(asked, 'Asked to tick off')).toBe('step 3')
    expect(block(asked, 'Ticked off')).toBeUndefined()
  })
})
