// @vitest-environment jsdom
/**
 * The project lead had three settings (on, may act, its model). The coordinator that replaced it is
 * the conversation's own model and always on: there is nothing for the person to keep up.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { SettingsPanel } from './SettingsPanel'
import { useSettings } from '../store/settings'

const BASE: any = {
  base_url: '', api_key: '', model: '', max_tokens: 4096,
  model_routing: true, categories: [],
}

beforeEach(() => {
  vi.restoreAllMocks()
  vi.spyOn(useSettings.getState(), 'load').mockResolvedValue(undefined)
  useSettings.setState({ settings: { ...BASE }, presets: [], models: [], testResult: null,
                         loading: false, saved: false } as any)
})

describe('the coordinator', () => {
  it('has no switch, no "may act" and no model of its own in Settings', async () => {
    for (const [section, heading] of [['servers', 'Roles'], ['agent', 'Working'], ['tools', 'Browser']]) {
      window.location.hash = `#${section}`
      render(<SettingsPanel />)
      expect(await screen.findByRole('heading', { name: heading })).toBeTruthy()   // the section rendered
      expect(screen.queryByLabelText(/project lead/i)).toBeNull()
      expect(screen.queryByText(/may act on its own/i)).toBeNull()
      cleanup()
    }
  })
})
