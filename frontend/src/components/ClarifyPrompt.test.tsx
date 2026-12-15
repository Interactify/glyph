// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ClarifyPrompt } from './ClarifyPrompt'
import { useClarify } from '../store/clarify'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
  useClarify.setState({ pending: [] })
})

describe('ClarifyPrompt', () => {
  it('single-choice: clicking an option answers immediately with that option', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<ClarifyPrompt id="c1" question="Which framework?" options={['React', 'Vue']} />)
    fireEvent.click(screen.getByText('React'))
    expect(spy).toHaveBeenCalledWith('c1', 'React')
  })

  it('multi-choice: toggling options does NOT submit until Answer, then sends the joined selection', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<ClarifyPrompt id="c2" question="Which features?" options={['Auth', 'Search', 'Chat']} multi />)
    fireEvent.click(screen.getByText(/Auth/))
    fireEvent.click(screen.getByText(/Chat/))
    expect(spy).not.toHaveBeenCalled()          // selecting must not answer immediately in multi mode
    fireEvent.click(screen.getByText(/^Answer/))
    expect(spy).toHaveBeenCalledWith('c2', 'Auth, Chat')
  })

  it('multi-choice: a ticked option plus free text are combined', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<ClarifyPrompt id="c3" question="Which platforms?" options={['Web', 'iOS']} multi />)
    fireEvent.click(screen.getByText(/Web/))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Android' } })
    fireEvent.click(screen.getByText(/^Answer/))
    expect(spy).toHaveBeenCalledWith('c3', 'Web, Android')
  })

  it('only the question text scrolls: options, answer box and Answer stay outside it', () => {
    const { container } = render(<ClarifyPrompt id="c9" question="Is this the whole plan?" options={['Yes', 'No']} />)
    const q = container.querySelector('[data-clarify-question]') as HTMLElement
    expect(q.className).toMatch(/overflow-y-auto/)
    expect(q.textContent).toBe('Is this the whole plan?')
    expect(q.contains(screen.getByText('Yes'))).toBe(false)
    expect(q.contains(screen.getByText(/^Answer/))).toBe(false)
    expect(q.contains(container.querySelector('textarea'))).toBe(false)
  })
})
