// @vitest-environment jsdom
import { describe, it, expect, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { IdeCockpit } from './IdeCockpit'
import { useSessionState, EMPTY_SLICE, type FileWrite } from '../store/sessionState'
import { useBlueprint } from '../store/blueprint'
import type { BlueprintNode } from '../lib/blueprintTree'

const SID = 'sess-ide'

const fw = (path: string, content: string, status: FileWrite['status']): FileWrite => ({
  path, folder: path.split('/').slice(0, -1).join('/'), name: path.split('/').pop()!,
  content, bytes: new Blob([content]).size, status, at: 0,
})

const NODES: BlueprintNode[] = [
  { id: 'n1', title: 'A', status: 'done', acceptance: '', interfaces: '', parent: null, children: [] },
  { id: 'n2', title: 'B', status: 'in_progress', acceptance: '', interfaces: '', parent: null, children: [] },
]

function seed(files: FileWrite[], extra: Partial<typeof EMPTY_SLICE> = {}) {
  useSessionState.setState({ slices: { [SID]: { ...EMPTY_SLICE, files, ...extra } } })
}

beforeEach(() => {
  useSessionState.setState({ slices: {} })
  useBlueprint.setState({ nodes: [], sessionId: null })
})

describe('IdeCockpit', () => {
  it('renders each file, grouped under its folder', () => {
    seed([fw('src/world.js', 'a', 'done'), fw('src/car.js', 'bb', 'writing')])
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText('src')).toBeTruthy()          // folder label
    expect(screen.getByText('world.js')).toBeTruthy()
    expect(screen.getByText('car.js')).toBeTruthy()
  })

  it('shows a ✓ and the size on a done file', () => {
    seed([fw('a.js', 'hello', 'done')])                    // 5 bytes
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText(/✓/)).toBeTruthy()
    expect(screen.getByText(/5 B/)).toBeTruthy()
  })

  it('marks the current (writing) file with a pulsing accent row', () => {
    seed([fw('a.js', 'x', 'done'), fw('b.js', 'y', 'writing')])
    const { container } = render(<IdeCockpit sessionId={SID} running />)
    const row = Array.from(container.querySelectorAll('[data-file-status]'))
      .find((el) => el.getAttribute('data-file-status') === 'writing')
    expect(row).toBeTruthy()
    expect((row as HTMLElement).style.color).toBe('var(--accent)')
  })

  it('shows an error marker on a failed write', () => {
    seed([fw('a.js', 'x', 'error')])
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText(/✗/)).toBeTruthy()
  })

  it('previews the current/last file by default', () => {
    seed([fw('a.js', 'ALPHA', 'done'), fw('b.js', 'BRAVO', 'writing')])
    render(<IdeCockpit sessionId={SID} running />)
    // default selection = the writing file (b.js)
    expect(screen.getByText('BRAVO')).toBeTruthy()
  })

  it('switches the preview when a file row is clicked (finished file too)', () => {
    seed([fw('a.js', 'ALPHA', 'done'), fw('b.js', 'BRAVO', 'done')])
    render(<IdeCockpit sessionId={SID} running={false} />)
    fireEvent.click(screen.getByText('a.js'))
    expect(screen.getByText('ALPHA')).toBeTruthy()
  })

  it('header shows the file count and a m:ss elapsed', () => {
    seed([fw('a.js', 'x', 'done'), fw('b.js', 'y', 'writing')], { runStartedAt: Date.now() })
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText(/2 files/)).toBeTruthy()
    expect(screen.getByText(/\d+:\d\d/)).toBeTruthy()      // elapsed present
  })

  it('header shows task N/M when a plan exists and a node is current', () => {
    useBlueprint.setState({ nodes: NODES, sessionId: SID })
    seed([fw('a.js', 'x', 'writing')], {
      currentActivity: { phase: 'execute', title: 'B', model: 'm', node_id: 'n2' },
    })
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText(/task 2\/2/)).toBeTruthy()
  })

  it('shows the live streamed tokens in the ticker', () => {
    seed([fw('a.js', 'x', 'writing')], { streamBuffer: 'generating the road grid…' })
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText(/generating the road grid/)).toBeTruthy()
  })

  it('shows a "generating…" state when running with no tokens yet', () => {
    seed([fw('a.js', 'x', 'writing')], { streamBuffer: '' })
    render(<IdeCockpit sessionId={SID} running />)
    expect(screen.getByText(/generating…/)).toBeTruthy()
  })
})

// Redesign A2 Task 5: motion only through the g-* classes. The cockpit's own inline `cockpit-pulse`
// keyframe animation bypassed the person's Motion setting (reduced / off are handled centrally,
// per class), so its live dots are now the square g-pulse and its cursor the g-cursor block.
describe('the cockpit moves only through g-* classes', () => {
  it('pulses the header and the writing file with g-pulse, never an inline animation', () => {
    seed([fw('a.js', 'x', 'done'), fw('b.js', 'y', 'writing')])
    const { container } = render(<IdeCockpit sessionId={SID} running />)
    const pulses = Array.from(container.querySelectorAll('[data-pulse="true"]'))
    expect(pulses.length).toBe(2)
    for (const p of pulses) expect(p.className).toContain('g-pulse')
    for (const el of Array.from(container.querySelectorAll<HTMLElement>('*'))) {
      expect(el.style.animation, el.outerHTML.slice(0, 80)).toBe('')
      expect(el.className?.toString() ?? '').not.toMatch(/animate-pulse/)
    }
  })

  it('does not pulse while nothing runs', () => {
    seed([fw('a.js', 'x', 'done')])
    const { container } = render(<IdeCockpit sessionId={SID} running={false} />)
    expect(container.querySelector('.g-pulse')).toBeNull()
  })

  it('ends a live stream with the g-cursor block', () => {
    seed([fw('a.js', 'x', 'writing')], { streamBuffer: 'hello' })
    const { container } = render(<IdeCockpit sessionId={SID} running />)
    expect(container.querySelector('.g-cursor')).not.toBeNull()
  })
})
