import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { lazyPanel } from './LazyPanel'

// Redesign A3 Task 2: a panel that is its own chunk holds its place with a small bordered skeleton
// while the chunk loads, and arriving neither moves the layout around it nor takes the keyboard.
function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((r) => { resolve = r })
  return { promise, resolve }
}

function Panel({ label }: { label: string }) {
  return <main className="flex-1" data-testid="panel">{label}</main>
}

describe('lazyPanel', () => {
  it('shows a bordered g-boot skeleton in the panel\'s own slot, then the panel with its props', async () => {
    const chunk = deferred<typeof Panel>()
    const Lazy = lazyPanel(() => chunk.promise)
    const { container } = render(<div className="flex"><Lazy label="hello" /></div>)

    const skeleton = container.querySelector('[data-panel-skeleton]') as HTMLElement
    expect(skeleton).not.toBeNull()
    expect(skeleton.parentElement).toBe(container.firstChild)             // the slot the panel will take
    expect(skeleton).toHaveClass('flex-1', 'min-w-0', 'min-h-0')          // …and it fills it the same way
    expect(skeleton).toHaveAttribute('aria-busy', 'true')
    const box = skeleton.firstElementChild as HTMLElement
    expect(box).toHaveClass('g-boot', 'border')
    expect(skeleton.querySelectorAll('[tabindex], button, input, a').length).toBe(0)

    await act(async () => { chunk.resolve(Panel) })
    expect(screen.getByTestId('panel')).toHaveTextContent('hello')
    expect(container.querySelector('[data-panel-skeleton]')).toBeNull()
  })

  it('an in-panel block (fill: false) does not grow into a page column', () => {
    const Lazy = lazyPanel(() => new Promise<typeof Panel>(() => {}), { fill: false })
    const { container } = render(<Lazy label="x" />)
    expect(container.querySelector('[data-panel-skeleton]')).not.toHaveClass('flex-1')
  })

  it('resolving leaves focus where it was', async () => {
    const chunk = deferred<typeof Panel>()
    const Lazy = lazyPanel(() => chunk.promise)
    render(<><button>here</button><Lazy label="later" /></>)
    const here = screen.getByRole('button', { name: 'here' })
    here.focus()
    await act(async () => { chunk.resolve(Panel) })
    expect(screen.getByTestId('panel')).toBeInTheDocument()
    expect(here).toHaveFocus()
  })
})

// A3 final review I3: before the split, every panel was in the entry and could not fail to load. A
// chunk can: the frontend is rebuilt while a window stays open (the old hashed names are gone, the
// server answers 404), or the line to a remote server drops. React.lazy rethrows at render, and with no
// boundary React unmounts the whole root — the conversation, the sidebar, a prompt waiting for an
// answer. The failure stays in the panel's own slot, with a way back.
describe('a panel whose chunk fails to load', () => {
  afterEach(() => {
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it("leaves the rest of the app standing and offers a reload in the panel's slot", async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})  // React reports the caught error
    const Lazy = lazyPanel<typeof Panel>(() => Promise.reject(new TypeError('Failed to fetch dynamically imported module')))
    const { container } = render(
      <div className="flex" data-testid="shell">
        <nav>the sidebar</nav>
        <Lazy label="never" />
      </div>,
    )
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })

    expect(screen.getByTestId('shell')).toBeInTheDocument()
    expect(screen.getByText('the sidebar')).toBeInTheDocument()
    const card = container.querySelector('[data-panel-failed]') as HTMLElement
    expect(card).not.toBeNull()
    expect(card.parentElement).toBe(screen.getByTestId('shell'))   // the panel's own slot
    expect(card).toHaveClass('flex-1', 'min-w-0', 'min-h-0')
    expect(card).toHaveAttribute('role', 'alert')
    expect(card).toHaveTextContent(/this panel failed to load/i)

    const reload = vi.fn()
    vi.stubGlobal('location', { ...window.location, reload })
    fireEvent.click(screen.getByRole('button', { name: /reload/i }))
    expect(reload).toHaveBeenCalledTimes(1)
  })

  it('a failing in-panel block (fill: false) stays a block', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    const Lazy = lazyPanel<typeof Panel>(() => Promise.reject(new Error('404')), { fill: false })
    const { container } = render(<Lazy label="x" />)
    await act(async () => { await new Promise((r) => setTimeout(r, 0)) })
    const card = container.querySelector('[data-panel-failed]') as HTMLElement
    expect(card).not.toBeNull()
    expect(card).not.toHaveClass('flex-1')
  })
})
