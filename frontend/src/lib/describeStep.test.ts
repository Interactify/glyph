/**
 * Describe a step by what it DOES, not how it ended.
 *
 * The collapsed line showed `tool · summary`, and a summary is how a step ENDED: 4,312 of 4,560
 * shell calls on a real database say "exit 0". So the line changed on every step and read the same
 * every time — "shell · exit 0" — and looked frozen to the person watching it.
 */
import { describe, it, expect } from 'vitest'
import { describeStep } from './describeStep'

const shell = (command: string, summary = 'exit 0') =>
  ({ tool: 'shell', args: JSON.stringify({ command }), summary })

describe('a shell step', () => {
  it('shows the command, not the exit code', () => {
    expect(describeStep(shell('npm run build'))).toBe('npm run build')
  })

  it('drops the cd that every command in a project starts with', () => {
    expect(describeStep(shell('cd /Users/alice/web/llmtest/cc/global-front && npm run verify:all')))
      .toBe('npm run verify:all')
  })

  it('stops before the plumbing that only filters the output', () => {
    expect(describeStep(shell('cd /x && npm run verify:all 2>&1 | grep -E "PASS|FAIL" | head -20')))
      .toBe('npm run verify:all')
  })

  it("uses the agent's own heading when it wrote one", () => {
    // The agents in that run echo a heading before looking at something — their own label for it.
    expect(describeStep(shell('cd /x && echo "=== bundled CSS contains the §7 polish layer? ===" && cat dist/a.css')))
      .toBe('bundled CSS contains the §7 polish layer?')
  })

  it('keeps a long command readable', () => {
    expect(describeStep(shell('node ' + 'scripts/verify-something-very-long.mjs '.repeat(8))).length)
      .toBeLessThanOrEqual(72)
  })
})

describe('other steps', () => {
  it('a file edit names the file, not the whole path', () => {
    expect(describeStep({ tool: 'files', args: JSON.stringify({ action: 'edit', path: 'global-front/src/core/lighting.js' }), summary: '' }))
      .toBe('edit · core/lighting.js')
  })

  it('a browser step says what it did and where', () => {
    expect(describeStep({ tool: 'browser', args: JSON.stringify({ action: 'screenshot', url: 'http://localhost:5173/menu' }), summary: '📷 ok' }))
      .toBe('screenshot · localhost:5173/menu')
  })

  it('a browser step with no url still says what it did', () => {
    expect(describeStep({ tool: 'browser', args: JSON.stringify({ action: 'read' }), summary: 'GLOBAL FRONT' }))
      .toBe('read · GLOBAL FRONT')
  })

  it('an MCP tool loses its server prefix', () => {
    expect(describeStep({ tool: 'fennara_76360d0f__validate_scene', args: '{}', summary: 'ok' }))
      .toBe('validate scene')
  })

  it('python shows its first real line', () => {
    expect(describeStep({ tool: 'python', args: JSON.stringify({ code: '\n# check\nimport json\nprint(1)' }), summary: '' }))
      .toBe('import json')
  })
})

describe('what it never says', () => {
  it('never offers an uninformative ending as the description', () => {
    for (const summary of ['exit 0', 'ok', 'error', '📷 ok', 'done', '']) {
      expect(describeStep({ tool: 'mystery', args: '{}', summary })).toBe('mystery')
    }
  })

  it('does use a summary that actually says something', () => {
    expect(describeStep({ tool: 'mystery', args: '{}', summary: 'read 3 files from the scene' }))
      .toBe('mystery · read 3 files from the scene')
  })

  it('survives arguments that are not JSON', () => {
    expect(describeStep({ tool: 'shell', args: 'not json', summary: 'exit 0' })).toBe('shell')
  })
})

describe('the rough edges real steps showed', () => {
  it('a session-id folder in a path is noise', () => {
    expect(describeStep({ tool: 'files', args: JSON.stringify({ action: 'edit', path: '.glyph/blueprints/b3332d3a9b2f4a03b656bf9b43cd0b33/manifest.json' }), summary: '' }))
      .toBe('edit · blueprints/manifest.json')     // the folder that means something stays
  })

  it('a heredoc is cut at the heredoc', () => {
    expect(describeStep(shell("cp manifest.json /tmp/manifest.bak.json && python3 - <<'PY'\nimport json\nPY")))
      .toBe('cp manifest.json /tmp/manifest.bak.json')
  })

  it('a redirect to /dev/null is plumbing too', () => {
    expect(describeStep(shell('pkill -P 23610 2>/dev/null; kill -9 23610 2>/dev/null; echo done')))
      .toBe('pkill -P 23610')
  })

  it('a chain shows the first thing it does', () => {
    expect(describeStep(shell('cd /x && npm install && npm run build'))).toBe('npm install')
  })
})

describe('input the way a person gives it', () => {
  const b = (args: Record<string, unknown>, summary = '') =>
    describeStep({ tool: 'browser', args: JSON.stringify(args), summary })
  it('names the key, the path of a drag, the wheel, the window and the wait', () => {
    expect(b({ action: 'press', key: 'Escape' })).toBe('press · Escape')
    expect(b({ action: 'drag', x: 400, y: 400.4, to_x: 600, to_y: 450 })).toBe('drag · 400,400 → 600,450')
    expect(b({ action: 'wheel', delta_y: -300 })).toBe('wheel · -300')
    expect(b({ action: 'resize', width: 800, height: 600 })).toBe('resize · 800×600')
    expect(b({ action: 'wait', ms: 500 })).toBe('wait · 500 ms')
  })
  it('a click at a point says where; a click on an element still says what came of it', () => {
    expect(b({ action: 'click', x: 300, y: 320 })).toBe('click · 300,320')
    expect(b({ action: 'click', element_index: 3 }, 'GLOBAL FRONT')).toBe('click · GLOBAL FRONT')
  })
})

describe('the review of the input actions', () => {
  const b = (args: Record<string, unknown>, summary = '') =>
    describeStep({ tool: 'browser', args: JSON.stringify(args), summary })
  it('a key given as text, a drag from an element, and a summary that only repeats the action', () => {
    expect(b({ action: 'press', text: 'Enter' })).toBe('press · Enter')
    expect(b({ action: 'drag', element_index: 4, to_x: 600, to_y: 450 })).toBe('drag · #4 → 600,450')
    expect(b({ action: 'console' }, 'console')).toBe('console')
    expect(b({ action: 'press' }, '📷 press')).toBe('press')
    expect(b({ action: 'console' }, '3 error(s) since this page loaded')).toBe('console · 3 error(s) since this page loaded')
  })
})
