// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'

const images = vi.fn()
vi.mock('../lib/api', () => ({ api: { imagesStatus: (...a: unknown[]) => images(...a), videoStatus: vi.fn() } }))

import { MediaStatus } from './MediaStatus'

beforeEach(() => vi.clearAllMocks())

describe('MediaStatus for images', () => {
  it('names the image model and the server, and which chat models wait while it renders', async () => {
    images.mockResolvedValue({ enabled: true, server: { id: 'p', name: 'Primary' }, model: 'Qwen-Image-2.1',
      exclusive: true, waiting_models: ['GLM-5.3-Flash'], rendering: null })
    render(<MediaStatus kind="image" />)
    expect(await screen.findByText('Qwen-Image-2.1 on Primary')).toBeTruthy()
    expect(screen.getByText('While an image renders, GLM-5.3-Flash on the same server waits (an image takes about half a minute).')).toBeTruthy()
  })

  it('says plainly when no server offers an image model', async () => {
    images.mockResolvedValue({ enabled: true, server: null, model: null, exclusive: false, rendering: null })
    render(<MediaStatus kind="image" />)
    expect(await screen.findByText('None of your model servers offers an image model.')).toBeTruthy()
  })

  it('tells once where the old local image model lies, so it can be deleted', async () => {
    images.mockResolvedValue({ enabled: true, server: { id: 'p', name: 'Primary' }, model: 'Qwen-Image-2.1',
      exclusive: false, rendering: null, leftover: { path: '/Users/x/.glyph/images', bytes: 33_100_000_000 } })
    render(<MediaStatus kind="image" />)
    expect(await screen.findByText(/The old local image model is still on disk: \/Users\/x\/\.glyph\/images \(33\.1 GB\)/)).toBeTruthy()
  })

  it('is off when images are off', async () => {
    images.mockResolvedValue({ enabled: false, server: null, model: null, exclusive: false, rendering: null })
    render(<MediaStatus kind="image" />)
    expect(await screen.findByText('Image generation is off.')).toBeTruthy()
  })
})
