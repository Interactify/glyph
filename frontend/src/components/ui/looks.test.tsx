// @vitest-environment jsdom
//
// Terminal Night's shared looks (redesign A2 Task 5) live in these primitives, so thirty panels get
// them by using a primitive rather than by repeating class strings. What each one must render:
//   buttons  g-press; primary = accent fill, secondary = bordered, danger = danger border and text
//   cards    1px border on --panel, no shadow
//   headers  the .eyebrow recipe, still a real heading where asked
//   inputs   bordered, the accent as the border on focus (the ring is index.css's :focus-visible)
//   empty    a small static pixel glyph + one line + one action
//   overlays (dialog, toast, row menu) g-glitch-in; menu rows g-row
import { describe, it, expect, beforeEach } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { Button, Card, INPUT, Input, Pill, Select, SectionHeader, Textarea } from './index'
import { EmptyState } from '../EmptyState'
import { Toasts } from '../Toasts'
import { ConfirmDialog } from '../ConfirmDialog'
import { RowMenu } from '../RowMenu'
import { useToasts } from '../../store/toasts'
import { confirmAction, useConfirm } from '../../store/confirm'

const cls = (el: Element) => el.className as string
const has = (el: Element, c: string) => cls(el).split(/\s+/).includes(c)

describe('Button', () => {
  it('presses (g-press) in every variant, and leaves motion to that class', () => {
    for (const v of ['primary', 'secondary', 'danger', 'ghost', 'subtle', 'warn'] as const) {
      const { unmount } = render(<Button variant={v}>{v}</Button>)
      const b = screen.getByRole('button', { name: v })
      expect(has(b, 'g-press'), v).toBe(true)
      expect(cls(b), v).not.toMatch(/\btransition-colors\b/)
      unmount()
    }
  })

  it('primary is the accent fill', () => {
    render(<Button>Go</Button>)
    const b = screen.getByRole('button')
    expect(has(b, 'bg-[var(--accent)]')).toBe(true)
    expect(has(b, 'text-[var(--on-accent)]')).toBe(true)
  })

  it('secondary is a border and no fill', () => {
    render(<Button variant="secondary">Later</Button>)
    const b = screen.getByRole('button')
    expect(has(b, 'border')).toBe(true)
    expect(has(b, 'border-[var(--border-soft)]')).toBe(true)
    expect(has(b, 'bg-transparent')).toBe(true)
  })

  it('danger is the danger colour as border and text — never a filled slab', () => {
    render(<Button variant="danger">Delete</Button>)
    const b = screen.getByRole('button')
    expect(has(b, 'border-[var(--danger)]')).toBe(true)
    expect(has(b, 'text-[var(--danger)]')).toBe(true)
    expect(has(b, 'bg-transparent')).toBe(true)
    expect(cls(b)).not.toContain('danger-btn')
  })
})

describe('Card', () => {
  it('is a 1px border on --panel, with no shadow', () => {
    const { container } = render(<Card>x</Card>)
    const c = container.firstElementChild!
    expect(has(c, 'border')).toBe(true)
    expect(has(c, 'border-[var(--border)]')).toBe(true)
    expect(has(c, 'bg-[var(--panel)]')).toBe(true)
    expect(cls(c)).not.toMatch(/shadow/)
  })
})

describe('SectionHeader', () => {
  it('is the eyebrow recipe', () => {
    render(<SectionHeader>Servers</SectionHeader>)
    expect(has(screen.getByText('Servers'), 'eyebrow')).toBe(true)
  })

  it('stays a real heading when asked to be one', () => {
    render(<SectionHeader as="h1">Inbox</SectionHeader>)
    const h = screen.getByRole('heading', { level: 1, name: 'Inbox' })
    expect(has(h, 'eyebrow')).toBe(true)
  })
})

describe('inputs', () => {
  it('Input, Textarea and Select share one bordered frame that turns accent on focus', () => {
    expect(INPUT).toContain('border-[var(--border-soft)]')
    expect(INPUT).toContain('focus:border-[var(--accent)]')
    render(<><Input aria-label="a" /><Textarea aria-label="b" /><Select aria-label="c"><option>x</option></Select></>)
    for (const name of ['a', 'b', 'c']) {
      const el = screen.getByLabelText(name)
      for (const c of INPUT.split(/\s+/)) expect(has(el, c), `${name} ${c}`).toBe(true)
    }
  })
})

describe('EmptyState', () => {
  it('leads with a small static pixel glyph, not a round icon badge', () => {
    const { container } = render(<EmptyState title="No servers" action={<button>Add</button>} />)
    const glyph = container.querySelector('[data-pixel-glyph]')!
    expect(glyph).not.toBeNull()
    expect(glyph.getAttribute('aria-hidden')).toBe('true')
    expect(glyph.getAttribute('class') ?? '').not.toMatch(/g-(pulse|blink|scan)|animate-/)
    expect(container.querySelector('.rounded-full')).toBeNull()
    expect(screen.getByText('No servers')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Add' })).toBeTruthy()
  })
})

describe('overlays', () => {
  beforeEach(() => {
    useToasts.setState({ toasts: [] })
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false })
  })

  it('a toast glitches in, bordered, without a shadow, led by its glyph', () => {
    render(<Toasts />)
    act(() => useToasts.getState().push('Could not save', 'error'))
    const t = document.querySelector('[data-toast="error"]')!
    expect(has(t, 'g-glitch-in')).toBe(true)
    expect(cls(t)).not.toMatch(/shadow|toast-in/)
    expect(t.textContent).toContain('✗')
  })

  it('the confirmation dialog glitches in, without a shadow', () => {
    render(<ConfirmDialog />)
    act(() => { void confirmAction({ title: 'Delete it?' }) })
    const d = screen.getByRole('dialog', { name: 'Delete it?' })
    expect(has(d, 'g-glitch-in')).toBe(true)
    expect(cls(d)).not.toMatch(/shadow|toast-in/)
  })

  it('a row menu glitches in; its items are g-row, a dangerous one in --danger', () => {
    render(<RowMenu actions={[
      { key: 'open', label: 'Open', icon: 'search', onSelect: () => {} },
      { key: 'drop', label: 'Remove', icon: 'delete', onSelect: () => {}, danger: true },
    ]} />)
    const trigger = screen.getByRole('button', { name: /more actions/i })
    expect(has(trigger, 'g-press')).toBe(true)
    fireEvent.click(trigger)
    const menu = screen.getByRole('menu')
    expect(has(menu, 'g-glitch-in')).toBe(true)
    expect(menu.getAttribute('style') ?? '').not.toMatch(/shadow/)
    for (const i of screen.getAllByRole('menuitem')) expect(has(i, 'g-row')).toBe(true)
    expect(has(screen.getByRole('menuitem', { name: 'Remove' }), 'text-[var(--danger)]')).toBe(true)
  })
})

describe('Pill', () => {
  it('is square and presses — no pill-round corners, no transition of its own', () => {
    render(<Pill active>verify</Pill>)
    const p = screen.getByRole('button', { name: 'verify' })
    expect(has(p, 'g-press')).toBe(true)
    expect(cls(p)).not.toMatch(/rounded-full|transition-colors/)
  })
})
