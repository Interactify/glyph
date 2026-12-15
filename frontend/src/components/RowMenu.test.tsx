import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { RowMenu, type RowAction } from './RowMenu'

const action = (over: Partial<RowAction> = {}): RowAction => ({
  key: 'explore', label: 'Explore', icon: 'search', onSelect: vi.fn(), ...over,
})

describe('RowMenu', () => {
  it('takes no room at all when a card has no secondary actions', () => {
    const { container } = render(<RowMenu actions={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  // The words stay: icon-only with the label on hover would be unreachable on touch and would put
  // a rebus in front of Dismiss, which is hard to undo.
  it('labels every item in words, not only an icon', () => {
    render(<RowMenu actions={[action(), action({ key: 'x', label: 'Dismiss', icon: 'delete', danger: true })]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    expect(screen.getByRole('menuitem', { name: 'Explore' })).toBeInTheDocument()
    expect(screen.getByRole('menuitem', { name: 'Dismiss' })).toBeInTheDocument()
  })

  it('runs the action and closes', () => {
    const onSelect = vi.fn()
    render(<RowMenu actions={[action({ onSelect })]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Explore' }))
    expect(onSelect).toHaveBeenCalled()
    expect(screen.queryByRole('menuitem')).toBeNull()
  })

  it('closes on Escape without running anything', () => {
    const onSelect = vi.fn()
    render(<RowMenu actions={[action({ onSelect })]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('menuitem')).toBeNull()
    expect(onSelect).not.toHaveBeenCalled()
  })

  it('opens a link item in a new tab rather than calling back', () => {
    render(<RowMenu actions={[action({ key: 'pr', label: 'Open the PR', icon: 'globe', href: 'https://gh/pr/7' })]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    const link = screen.getByRole('menuitem', { name: 'Open the PR' })
    expect(link).toHaveAttribute('href', 'https://gh/pr/7')
    expect(link).toHaveAttribute('target', '_blank')
  })

  // Inside the row it lengthened the list it sat in, and its last items had to be scrolled to.
  it('floats the open panel on the page, outside the row it belongs to', () => {
    const { container } = render(<RowMenu actions={[action()]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    const menu = screen.getByRole('menu')
    expect(container.contains(menu)).toBe(false)
    expect(menu.parentElement).toBe(document.body)
  })

  it('a press inside the floating panel is not a click away', () => {
    render(<RowMenu actions={[action()]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    fireEvent.mouseDown(screen.getByRole('menuitem', { name: 'Explore' }))
    expect(screen.getByRole('menu')).toBeInTheDocument()
    fireEvent.mouseDown(document.body)
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('opens upward when the trigger sits too near the foot of the window', () => {
    render(<RowMenu actions={[action()]} />)
    const btn = screen.getByRole('button', { name: /more actions/i })
    const h = window.innerHeight
    btn.getBoundingClientRect = () => ({ top: h - 30, bottom: h - 10, left: 100, right: 120, width: 20, height: 20, x: 100, y: h - 30, toJSON: () => ({}) }) as DOMRect
    const tall = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(120)
    fireEvent.click(btn)
    const top = parseFloat(screen.getByRole('menu').style.top)
    tall.mockRestore()
    expect(top).toBe(h - 30 - 4 - 120)
  })

  it('a scroll behind it closes it rather than leaving it hanging', () => {
    render(<RowMenu actions={[action()]} />)
    fireEvent.click(screen.getByRole('button', { name: /more actions/i }))
    fireEvent.scroll(window)
    expect(screen.queryByRole('menu')).toBeNull()
  })
})
