// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { AreaPrompt } from './AreaPrompt'
import { useClarify } from '../store/clarify'

const QS = [
  { question: 'Hvor mange fraktioner?', options: ['1', '2'], recommended: '1', multi: false },
  { question: 'Enhedstyper?', options: ['Tanks', 'Fly', 'Flåde'], recommended: 'Tanks', multi: true },
]

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
  useClarify.setState({ pending: [] })
})

describe('AreaPrompt', () => {
  it('pre-selects every recommendation and sends them as one answer', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<AreaPrompt id="a1" area="Units" intro="Om units" questions={QS} />)
    expect(screen.getByText('Units')).toBeTruthy()
    fireEvent.click(screen.getByText(/^Send answers/))
    expect(spy).toHaveBeenCalledWith('a1', JSON.stringify({ answers: [
      { question: 'Hvor mange fraktioner?', answer: '1' },
      { question: 'Enhedstyper?', answer: 'Tanks' },
    ] }))
  })

  it('changing a choice and ticking a second multi option is what gets sent', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<AreaPrompt id="a2" area="Units" intro="" questions={QS} />)
    fireEvent.click(screen.getByText('2'))
    fireEvent.click(screen.getByText(/Fly/))
    fireEvent.click(screen.getByText(/^Send answers/))
    const sent = JSON.parse(spy.mock.calls[0][1] as string)
    expect(sent.answers[0].answer).toBe('2')
    expect(sent.answers[1].answer).toBe('Tanks, Fly')
  })

  it('marks the recommended option', () => {
    render(<AreaPrompt id="a3" area="Units" intro="" questions={QS} />)
    expect(screen.getAllByText(/recommended/i).length).toBe(2)
  })

  it('free text instead of the choices is sent as plain text', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<AreaPrompt id="a4" area="Units" intro="" questions={QS} />)
    fireEvent.change(screen.getByPlaceholderText(/or write/i), { target: { value: 'anbefalingerne, men futuristisk' } })
    fireEvent.click(screen.getByText(/^Send text/))
    expect(spy).toHaveBeenCalledWith('a4', 'anbefalingerne, men futuristisk')
  })

  it('deselecting the only selected option of a multi-select question leaves "Send answers" disabled, and clicking it sends nothing', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<AreaPrompt id="a5" area="Units" intro="" questions={QS} />)
    fireEvent.click(screen.getByText(/Tanks/))
    const button = screen.getByText(/^Send answers/)
    expect((button as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(button)
    expect(spy).not.toHaveBeenCalled()
  })

  it('re-selecting an option re-enables "Send answers" and the full answer is sent', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<AreaPrompt id="a6" area="Units" intro="" questions={QS} />)
    fireEvent.click(screen.getByText(/Tanks/))
    fireEvent.click(screen.getByText(/Fly/))
    const button = screen.getByText(/^Send answers/)
    expect((button as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(button)
    expect(spy).toHaveBeenCalledWith('a6', JSON.stringify({ answers: [
      { question: 'Hvor mange fraktioner?', answer: '1' },
      { question: 'Enhedstyper?', answer: 'Fly' },
    ] }))
  })

  it('a card where every question has a selection has "Send answers" enabled immediately', () => {
    render(<AreaPrompt id="a7" area="Units" intro="" questions={QS} />)
    const button = screen.getByText(/^Send answers/)
    expect((button as HTMLButtonElement).disabled).toBe(false)
  })

  it('free text can still be sent while a multi-select question has nothing selected', () => {
    const spy = vi.spyOn(useClarify.getState(), 'answer').mockResolvedValue()
    render(<AreaPrompt id="a8" area="Units" intro="" questions={QS} />)
    fireEvent.click(screen.getByText(/Tanks/))
    fireEvent.change(screen.getByPlaceholderText(/or write/i), { target: { value: 'custom answer' } })
    fireEvent.click(screen.getByText(/^Send text/))
    expect(spy).toHaveBeenCalledWith('a8', 'custom answer')
  })

  it('only the questions scroll: the send controls stay outside the scrolling list', () => {
    const { container } = render(<AreaPrompt id="a9" area="Units" intro="Om units" questions={QS} />)
    const list = container.querySelector('[data-area-questions]') as HTMLElement
    expect(list.className).toMatch(/overflow-y-auto/)
    expect(list.contains(screen.getByText('Hvor mange fraktioner?'))).toBe(true)
    expect(list.contains(screen.getByText(/^Send answers/))).toBe(false)
    expect(list.contains(screen.getByPlaceholderText(/or write/i))).toBe(false)
  })
})
