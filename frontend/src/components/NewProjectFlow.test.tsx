import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { NewProjectFlow } from './NewProjectFlow'
import { api } from '../lib/api'

beforeEach(() => {
  vi.restoreAllMocks()
})

afterEach(cleanup)

describe('NewProjectFlow', () => {
  it('gives the description real room and explains the curious Project Lead interview', () => {
    render(<NewProjectFlow sessionId="s1" onDone={() => {}} />)
    const box = screen.getByPlaceholderText(/describe what you want to build/i)
    expect(box.tagName).toBe('TEXTAREA')
    expect(Number(box.getAttribute('rows'))).toBeGreaterThanOrEqual(6)
    expect(screen.getByText(/Project Lead/i)).toBeTruthy()
  })

  it('shows the whole journey stages', () => {
    render(<NewProjectFlow sessionId="s1" onDone={() => {}} />)
    expect(screen.getByText('Describe')).toBeTruthy()
    expect(screen.getByText('Interview & Spec')).toBeTruthy()
    expect(screen.getByText('Plan')).toBeTruthy()
    expect(screen.getByText('Run')).toBeTruthy()
  })

  it('disables Start planning when description is empty', () => {
    render(<NewProjectFlow sessionId="s1" onDone={() => {}} />)
    const btn = screen.getByRole('button', { name: /start planning/i }) as HTMLButtonElement
    expect(btn.disabled).toBe(true)
  })

  it('hands off directly to project-build without pre-drafting legacy guessed scope', async () => {
    const enqueue = vi.spyOn(api, 'enqueueTask').mockResolvedValue({ ok: true } as any)
    const draft = vi.spyOn(api, 'draftScope').mockResolvedValue({ ok: true } as any)
    const onDone = vi.fn()
    render(<NewProjectFlow sessionId="s1" onDone={onDone} />)

    fireEvent.change(screen.getByPlaceholderText(/describe what you want to build/i), {
      target: { value: 'A classic Super Mario game' },
    })
    fireEvent.click(screen.getByRole('button', { name: /start planning/i }))

    await waitFor(() => expect(enqueue).toHaveBeenCalledWith(
      's1', 'A classic Super Mario game', '', false, 'grundig', true, 'project-build',
    ))
    expect(draft).not.toHaveBeenCalled()
    expect(onDone).toHaveBeenCalled()
  })

  it('offers an example of a good description', () => {
    render(<NewProjectFlow sessionId="s1" onDone={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: /example/i }))
    expect(screen.getByText(/Super Mario-style platformer/i)).toBeTruthy()
  })
})
