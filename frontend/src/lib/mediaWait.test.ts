import { describe, it, expect } from 'vitest'
import { renderingText } from './mediaWait'

describe('renderingText', () => {
  it('names what renders: an image or a video', () => {
    expect(renderingText('image', 'Primary')).toBe('waiting — an image is rendering on Primary')
    expect(renderingText('video', 'Primary')).toBe('waiting — a video is rendering on Primary')
  })

  it('a call from before kinds were sent reads as a render, never a wrong kind', () => {
    expect(renderingText(undefined, 'Primary')).toBe('waiting — a render is running on Primary')
  })
})
