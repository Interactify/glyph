import { render, screen, fireEvent, act } from '@testing-library/react'
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { RailToggle, useRailShortcut } from './RailToggle'
import { ActivityRail } from './ActivityRail'
import { RAIL_CACHE_KEY, useRail, useRailAutoOpen } from '../store/rail'
import { useApprovals } from '../store/approvals'
import { usePasswords } from '../store/passwords'
import { useVerify } from '../store/verify'
vi.mock('../lib/api')

function Harness() {
  useRailShortcut()
  useRailAutoOpen()
  const open = useRail((s) => s.open)
  return (
    <div>
      <textarea aria-label="Describe a task" />
      <RailToggle />
      <ActivityRail sessionId={null} onOpenSession={() => {}} onNavigate={() => {}}
        open={open} onClose={() => useRail.getState().setOpen(false)} />
    </div>
  )
}

const toggle = () => screen.getByRole('button', { name: 'Activity' })
const rail = () => screen.queryByRole('complementary', { name: /activity/i })

describe('the activity rail is hidden until asked for', () => {
  beforeEach(() => {
    try { localStorage.removeItem(RAIL_CACHE_KEY) } catch { /* no storage */ }
    useRail.setState({ open: false, seen: [] })
    useApprovals.setState({ pending: [] })
    usePasswords.setState({ pending: [] })
    useVerify.setState({ escalations: [] })
  })

  it('is closed by default, and takes no room when closed', () => {
    render(<Harness />)
    expect(rail()).toBeNull()
    expect(toggle()).toHaveAttribute('aria-expanded', 'false')
  })

  it('opens and closes from the toggle, which is icon-only', () => {
    render(<Harness />)
    expect(toggle().textContent).toBe('')
    fireEvent.click(toggle())
    expect(rail()).toBeInTheDocument()
    expect(toggle()).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(toggle())
    expect(rail()).toBeNull()
  })

  it('opens and closes on ⌘. and on Ctrl ., even while a text field has the keyboard', () => {
    render(<Harness />)
    const composer = screen.getByLabelText('Describe a task')
    composer.focus()
    fireEvent.keyDown(composer, { key: '.', metaKey: true })
    expect(rail()).toBeInTheDocument()
    fireEvent.keyDown(composer, { key: '.', ctrlKey: true })
    expect(rail()).toBeNull()
  })

  it('leaves a bare "." to the field being typed in', () => {
    render(<Harness />)
    fireEvent.keyDown(screen.getByLabelText('Describe a task'), { key: '.' })
    expect(rail()).toBeNull()
  })

  it('names its shortcut on the toggle', () => {
    render(<Harness />)
    expect(toggle().getAttribute('title')).toMatch(/(⌘\.|Ctrl \.)/)
  })

  it('remembers the choice for the next load', () => {
    render(<Harness />)
    fireEvent.click(toggle())
    expect(localStorage.getItem(RAIL_CACHE_KEY)).toBe('open')
  })
})

describe('nothing that needs the person hides in the rail', () => {
  beforeEach(() => {
    try { localStorage.removeItem(RAIL_CACHE_KEY) } catch { /* no storage */ }
    useRail.setState({ open: false, seen: [] })
    useApprovals.setState({ pending: [] })
    usePasswords.setState({ pending: [] })
    useVerify.setState({ escalations: [] })
  })

  it('opens by itself for a new approval, and shows it', () => {
    render(<Harness />)
    act(() => useApprovals.getState().add({ id: 'a1', command: 'rm -rf build' }))
    expect(rail()).toBeInTheDocument()
    expect(screen.getByText('rm -rf build')).toBeInTheDocument()
  })

  it('badges the toggle with a pulsing warn dot and the count', () => {
    render(<Harness />)
    expect(screen.queryByTestId('rail-needs-you')).toBeNull()
    act(() => {
      useApprovals.getState().add({ id: 'a1', command: 'make' })
      usePasswords.getState().add({ id: 'p1', prompt: 'sudo password for alice' })
      useVerify.getState().addEscalation({ id: 'e1', feedback: 'no' })
    })
    const badge = screen.getByTestId('rail-needs-you')
    expect(badge.textContent).toContain('3')
    const dot = badge.querySelector('.g-pulse') as HTMLElement
    expect(dot).not.toBeNull()
    expect(dot.className).toContain('bg-[var(--warn)]')
  })

  it('keeps the badge while the rail is open, so the count is never out of sight', () => {
    render(<Harness />)
    act(() => useApprovals.getState().add({ id: 'a1', command: 'make' }))
    expect(screen.getByTestId('rail-needs-you').textContent).toContain('1')
  })

  it('respects being closed on a prompt until the next prompt arrives', () => {
    render(<Harness />)
    act(() => useApprovals.getState().add({ id: 'a1', command: 'make' }))
    fireEvent.click(toggle())
    expect(rail()).toBeNull()
    // The list is rebuilt (a new array) with the same prompt still in it: not a new prompt.
    act(() => useApprovals.setState((s) => ({ pending: [...s.pending] })))
    expect(rail()).toBeNull()
    act(() => usePasswords.getState().add({ id: 'p1', prompt: 'sudo password for alice' }))
    expect(rail()).toBeInTheDocument()
  })

  it('opens for a prompt that was already waiting when the app loaded', () => {
    useVerify.setState({ escalations: [{ id: 'e1', feedback: 'rejected' }] })
    render(<Harness />)
    expect(rail()).toBeInTheDocument()
  })
})
