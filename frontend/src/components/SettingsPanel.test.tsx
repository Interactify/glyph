// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'

const mockSetField = vi.fn()
const mockPush = vi.fn()
const mockAddServer = vi.fn()
const mockUpdateServer = vi.fn()
const mockRemoveServer = vi.fn()
const mockRefreshServer = vi.fn()

const BASE_SETTINGS = {
  base_url: 'http://localhost:11434/v1',
  model: 'qwen',
  api_key: '',
  utility_model: '',
  execution_model: '',
  categories: [],
  approve_risky: false,
  browser_vision: false,
  godot_backend: 'both',
  searxng_url: 'http://localhost:8888',
  workspace: '/Users/x/.glyph/workspace',
  model_routing: true,
  single_model: false,
  self_improve: true,
  loop_nudge: 3,
  loop_stop: 5,
  skill_archive_days: 7,
  learned_context: 0,
  loaded_context: 0,
}

let currentSettings = BASE_SETTINGS
let currentModels: string[] = []
let currentModelsFor = ''
let currentServerModels: Record<string, { models: string[]; for: string; ok?: boolean; msg?: string }> = {}
let currentDirty: string[] = []
const mockSaveSection = vi.fn(async () => {})

vi.mock('../store/settings', () => ({
  providerKey: (s: { base_url: string; api_key: string }) => `${s.base_url}\n${s.api_key}`,
  useSettings: () => ({
    settings: currentSettings,
    presets: [
      { id: 'ollama', name: 'Ollama', base_url: 'http://localhost:11434/v1' },
      { id: 'llamacpp', name: 'llama.cpp', base_url: 'http://localhost:8080/v1' },
      { id: 'custom', name: 'Custom (OpenAI-compatible)', base_url: '' },
    ],
    models: currentModels,
    modelsFor: currentModelsFor,
    testResult: null,
    saved: false,
    load: vi.fn(),
    setField: mockSetField,
    save: vi.fn(),
    testConnection: vi.fn(),
    addCategory: vi.fn(),
    updateCategory: vi.fn(),
    removeCategory: vi.fn(),
    serverModels: currentServerModels,
    saveSection: mockSaveSection,
    dirtyKeys: () => currentDirty,
    addServer: mockAddServer,
    updateServer: mockUpdateServer,
    removeServer: mockRemoveServer,
    refreshServer: mockRefreshServer,
  }),
}))

// useToasts is called both as a hook and via useToasts.getState().push(...) in SettingsPanel —
// mirror the real zustand shape so both call styles work.
vi.mock('../store/toasts', () => {
  const useToasts = Object.assign(() => ({ add: vi.fn() }), { getState: () => ({ push: mockPush }) })
  return { useToasts }
})
vi.mock('../store/auth', () => ({ useAuth: () => ({ user: null }) }))
vi.mock('../store/confirm', () => ({ confirmAction: vi.fn() }))
vi.mock('./PhoneSettings', () => ({ PhoneSettings: () => null }))  // its own test covers it; this api mock has no phone calls
vi.mock('../lib/api', () => ({
  api: {
    getSettings: vi.fn(async () => ({ ...BASE_SETTINGS, presets: [] })),
    saveSettings: vi.fn(async () => {}),
    saveAppearance: vi.fn(async () => ({ ok: true })),
    fetchModels: vi.fn(async () => ({ ok: true, models: [] })),
    version: vi.fn(async () => ({ commit: 'abc', dirty: false })),
    authStatus: vi.fn(async () => ({ network_access: false, has_credentials: false, authed: false })),
    setCredentials: vi.fn(async () => ({ ok: true })),
    setNetwork: vi.fn(async () => ({ ok: true })),
    videoStatus: vi.fn(async () => ({ enabled: false, server: null, model: null, exclusive: false, rendering: null })),
    imagesStatus: vi.fn(async () => ({ enabled: false, server: null, model: null, exclusive: false, rendering: null })),
  },
}))

import { SettingsPanel } from './SettingsPanel'

/** The panel, opened at one section by its deep link. */
function renderAt(section: 'servers' | 'agent' | 'tools' | 'access' | 'appearance') {
  window.location.hash = `#${section}`
  return render(<SettingsPanel />)
}
import { api } from '../lib/api'
import { THEMES, DEFAULT_THEME_ID } from '../themes'

beforeEach(() => {
  vi.clearAllMocks()
  currentSettings = BASE_SETTINGS
  currentModels = []
  currentModelsFor = ''
  currentServerModels = {}
  currentDirty = []
  window.location.hash = ''
})

describe('SettingsPanel — Loop guards section', () => {
  it('renders the two loop-guard inputs with their default values', () => {
    renderAt('agent')
    expect(screen.getByText(/Loop guards/i)).toBeTruthy()
    expect(screen.queryByText(/Reasoning cap/i)).toBeNull()
    expect(screen.getByText(/Nudge after/i)).toBeTruthy()
    expect(screen.getAllByText(/Stop after/i).length).toBeGreaterThan(0)

    const inputs = screen.getAllByRole('spinbutton')
    const nudgeInput = inputs.find((el) => (el as HTMLInputElement).value === '3')
    const stopInput = inputs.find((el) => (el as HTMLInputElement).value === '5')
    expect(nudgeInput).toBeTruthy()
    expect(stopInput).toBeTruthy()
  })

  it('calls setField with loop_nudge and a number on change', () => {
    renderAt('agent')
    const inputs = screen.getAllByRole('spinbutton')
    const nudgeInput = inputs.find((el) => (el as HTMLInputElement).value === '3')!
    fireEvent.change(nudgeInput, { target: { value: '4' } })
    expect(mockSetField).toHaveBeenCalledWith('loop_nudge', 4)
  })

  it('calls setField with loop_stop and a number on change', () => {
    renderAt('agent')
    const inputs = screen.getAllByRole('spinbutton')
    const stopInput = inputs.find((el) => (el as HTMLInputElement).value === '5')!
    fireEvent.change(stopInput, { target: { value: '7' } })
    expect(mockSetField).toHaveBeenCalledWith('loop_stop', 7)
  })
})

describe('SettingsPanel — single-model mode', () => {
  it('renders the "Use one model for everything" checkbox unchecked by default', () => {
    renderAt('servers')
    const checkbox = screen.getByLabelText(/use one model for everything/i) as HTMLInputElement
    expect(checkbox).toBeTruthy()
    expect(checkbox.checked).toBe(false)
  })

  it('toggling the checkbox calls setField with single_model true', () => {
    renderAt('servers')
    const checkbox = screen.getByLabelText(/use one model for everything/i)
    fireEvent.click(checkbox)
    expect(mockSetField).toHaveBeenCalledWith('single_model', true)
  })

  it('when single_model is off, the per-role model selects and model_routing checkbox are enabled', () => {
    currentSettings = { ...BASE_SETTINGS, single_model: false }
    renderAt('servers')
    const roleSelects = screen.getAllByPlaceholderText(/inherit main|press Test connection/i) as HTMLInputElement[]
    for (const el of roleSelects) expect(el.disabled).toBe(false)
    const routingCheckbox = screen.getByLabelText(/switch model automatically by category/i) as HTMLInputElement
    expect(routingCheckbox.disabled).toBe(false)
  })

  it('when single_model is on, the per-role model inputs and the model_routing checkbox are disabled', () => {
    currentSettings = { ...BASE_SETTINGS, single_model: true }
    renderAt('servers')
    const checkbox = screen.getByLabelText(/use one model for everything/i) as HTMLInputElement
    expect(checkbox.checked).toBe(true)

    const roleInputs = screen.getAllByPlaceholderText(/inherit main|press Test connection/i) as HTMLInputElement[]
    expect(roleInputs.length).toBeGreaterThan(0)
    for (const el of roleInputs) expect(el.disabled).toBe(true)

    const routingCheckbox = screen.getByLabelText(/switch model automatically by category/i) as HTMLInputElement
    expect(routingCheckbox.disabled).toBe(true)

    expect(screen.getByText(/every role runs the main model/i)).toBeTruthy()
  })

  it('lists llama.cpp as a provider and fills its base_url on select', () => {
    renderAt('servers')
    const llamaOption = screen.getByRole('option', { name: /llama\.cpp/i })
    const providerSelect = llamaOption.closest('select') as HTMLSelectElement
    fireEvent.change(providerSelect, { target: { value: 'llamacpp' } })
    expect(mockSetField).toHaveBeenCalledWith('base_url', 'http://localhost:8080/v1')
  })
})

describe('SettingsPanel — no dynamic toolsets switch', () => {
  // One mechanism for every model tier: a run is shown a small core and asks `find_tool` for the
  // rest. There is nothing to switch, so there is no switch.
  it('does not render a "dynamic toolsets" checkbox', () => {
    renderAt('tools')
    expect(screen.queryByLabelText(/dynamic toolsets/i)).toBeNull()
  })
})

describe('SettingsPanel — workspace', () => {
  it('renders the workspace field and updates it via setField', () => {
    renderAt('tools')
    const input = screen.getByPlaceholderText(/glyph\/workspace/i) as HTMLInputElement
    fireEvent.change(input, { target: { value: '/data/repos' } })
    expect(mockSetField).toHaveBeenCalledWith('workspace', '/data/repos')
  })
})

describe('SettingsPanel — GitHub', () => {
  // The global watch switch went with the old watcher (2026-11-28): the issue desk is per part.
  it('has no global watch switch, and says where the issue desk is turned on', () => {
    renderAt('tools')
    expect(screen.queryByLabelText(/watch github repos/i)).toBeNull()
    expect(screen.getByText(/Parts tab/i)).toBeInTheDocument()
  })
})

describe('SettingsPanel — Godot backend', () => {
  it('choosing "fennara" calls setField with godot_backend', () => {
    renderAt('tools')
    const select = screen.getByRole('option', { name: /Fennara only/i }).closest('select') as HTMLSelectElement
    fireEvent.change(select, { target: { value: 'fennara' } })
    expect(mockSetField).toHaveBeenCalledWith('godot_backend', 'fennara')
  })

  it('offers the editor-restart switch, on by default, and says what a restart costs', () => {
    renderAt('tools')
    const box = screen.getByLabelText(/Restart the Godot editor/i) as HTMLInputElement
    // The fixture omits the field, exactly as a settings blob saved before this existed does.
    expect(box.checked).toBe(true)
    // The cost has to be on the screen next to the switch, not only in a commit message.
    expect(screen.getByText(/unsaved scene edits in it are lost/i)).toBeTruthy()
    fireEvent.click(box)
    expect(mockSetField).toHaveBeenCalledWith('godot_editor_autorestart', false)
  })
})

describe('SettingsPanel — what window is actually in force', () => {
  // A ceiling learned from one provider rejection outlived the load it described: a 262,144-token
  // Ollama model served at 8,192, with nothing on screen saying so.
  it('reports the window the provider says is loaded', () => {
    currentSettings = { ...BASE_SETTINGS, loaded_context: 262144 }
    renderAt('servers')
    expect(screen.getByText(/262,144/)).toBeTruthy()
  })

  it('names a learned ceiling and how to clear it', () => {
    currentSettings = { ...BASE_SETTINGS, learned_context: 8192, loaded_context: 262144 }
    renderAt('servers')
    expect(screen.getByText(/8,192/)).toBeTruthy()
    expect(screen.getByText(/refused a prompt/i)).toBeTruthy()
  })

  it('says nothing when there is nothing to report', () => {
    currentSettings = { ...BASE_SETTINGS }
    renderAt('servers')
    expect(screen.queryByText(/refused a prompt/i)).toBeNull()
  })
})

describe('SettingsPanel — the model dropdown is the current provider\'s list', () => {
  it('does not offer a list another provider gave', () => {
    // Listed while Base URL was LM Studio; the field now says Ollama. Picking from that list is how a
    // save ends in "Not available on this provider" for a model the dropdown itself offered.
    currentModels = ['unsloth/Qwen3.8-Flash-Next-GGUF']
    currentModelsFor = 'http://localhost:1234/v1\n'
    renderAt('servers')
    expect(screen.queryByRole('option', { name: 'unsloth/Qwen3.8-Flash-Next-GGUF' })).toBeNull()
    expect(screen.getByPlaceholderText(/or press 'Test connection' for a list/)).toBeTruthy()
  })

  it('offers the list this provider gave, and says so when the saved model is not on it', () => {
    currentSettings = { ...BASE_SETTINGS, model: 'qwen-old' }
    currentModels = ['qwen3.8:27b', 'qwen3.8:8b']
    currentModelsFor = `${BASE_SETTINGS.base_url}\n${BASE_SETTINGS.api_key}`
    renderAt('servers')
    expect(screen.getAllByRole('option', { name: 'qwen3.8:27b' }).length).toBeGreaterThan(0)
    // the one place the main model is chosen says so (the Orchestrator row was the same key)
    const stale = screen.getAllByRole('option', { name: 'qwen-old — not offered by this provider' })
    expect(stale.length).toBe(1)
    // and it is the one shown as selected, not whichever model happens to be first
    for (const o of stale) expect((o as HTMLOptionElement).selected).toBe(true)
  })
})

describe('SettingsPanel — a name the provider does not list can still be typed', () => {
  it('offers "Type a model name…" beside the list, and typing sets the model', () => {
    currentModels = ['qwen3.8:27b']
    currentModelsFor = `${BASE_SETTINGS.base_url}\n${BASE_SETTINGS.api_key}`
    renderAt('servers')
    const select = screen.getAllByRole('combobox').find((el) =>
      Array.from((el as HTMLSelectElement).options).some((o) => o.value === 'qwen3.8:27b')) as HTMLSelectElement
    fireEvent.change(select, { target: { value: '__type_a_model_name__' } })
    const box = screen.getByPlaceholderText(/or press 'Test connection' for a list/) as HTMLInputElement
    fireEvent.change(box, { target: { value: 'deepseek-v4-flash' } })
    expect(mockSetField).toHaveBeenCalledWith('model', 'deepseek-v4-flash')
    expect(mockSetField).not.toHaveBeenCalledWith('model', '__type_a_model_name__')
    fireEvent.click(screen.getByRole('button', { name: 'Pick from list' }))
    expect(screen.queryByPlaceholderText(/or press 'Test connection' for a list/)).toBeNull()
  })
})

// Learned skills are archived after `skill_archive_days` unused days, 0 = never. The backend honoured
// both and no client could set either, so a skill someone relied on vanished after a quiet week.
describe('SettingsPanel — archiving learned skills', () => {
  it('shows the window in force and saves a new one', () => {
    currentSettings = { ...BASE_SETTINGS, skill_archive_days: 7 }
    renderAt('agent')
    expect((screen.getByRole('checkbox', { name: /archive learned skills/i }) as HTMLInputElement).checked).toBe(true)
    const days = screen.getByRole('spinbutton', { name: /days unused/i }) as HTMLInputElement
    expect(days.value).toBe('7')
    fireEvent.change(days, { target: { value: '30' } })
    expect(mockSetField).toHaveBeenCalledWith('skill_archive_days', 30)
  })

  it('turning it off saves 0', () => {
    currentSettings = { ...BASE_SETTINGS, skill_archive_days: 7 }
    renderAt('agent')
    fireEvent.click(screen.getByRole('checkbox', { name: /archive learned skills/i }))
    expect(mockSetField).toHaveBeenCalledWith('skill_archive_days', 0)
  })

  it('reads 0 as off, and turning it back on starts from a week', () => {
    currentSettings = { ...BASE_SETTINGS, skill_archive_days: 0 }
    renderAt('agent')
    const box = screen.getByRole('checkbox', { name: /archive learned skills/i }) as HTMLInputElement
    expect(box.checked).toBe(false)
    expect(screen.queryByRole('spinbutton', { name: /days unused/i })).toBeNull()
    fireEvent.click(box)
    expect(mockSetField).toHaveBeenCalledWith('skill_archive_days', 7)
  })

  it('does not save a window of no days while the field is being retyped', () => {
    currentSettings = { ...BASE_SETTINGS, skill_archive_days: 7 }
    renderAt('agent')
    const days = screen.getByRole('spinbutton', { name: /days unused/i }) as HTMLInputElement
    fireEvent.change(days, { target: { value: '' } })
    expect(mockSetField).not.toHaveBeenCalledWith('skill_archive_days', expect.anything())
    // Left empty, the field must not read as if nothing were in force: it shows the window again.
    fireEvent.blur(days)
    expect(days.value).toBe('7')
  })
})

describe('SettingsPanel — Video section', () => {
  it('switching video generation on calls setField', () => {
    renderAt('tools')
    fireEvent.click(screen.getByLabelText(/video generation/i))
    expect(mockSetField).toHaveBeenCalledWith('video_gen_enabled', true)
  })
})

describe('SettingsPanel — Images section', () => {
  it('switching image generation on calls setField', () => {
    renderAt('tools')
    fireEvent.click(screen.getByLabelText(/image generation/i))
    expect(mockSetField).toHaveBeenCalledWith('image_gen_enabled', true)
  })

  it('shows the server status and no endpoint, key or model fields', () => {
    renderAt('tools')
    expect(api.imagesStatus).toHaveBeenCalled()
    expect(screen.queryByLabelText(/image endpoint/i)).toBeNull()
    expect(screen.queryByLabelText(/image api key/i)).toBeNull()
    expect(screen.queryByLabelText(/image model/i)).toBeNull()
  })
})

describe('SettingsPanel — Search section', () => {
  it('offers browser, SearXNG and Brave, with the browser chosen when nothing is saved', () => {
    renderAt('tools')
    const select = screen.getByLabelText(/search with/i) as HTMLSelectElement
    // The fixture omits the field, exactly as a settings blob saved before this existed does.
    expect(select.value).toBe('browser')
    expect([...select.options].map((o) => o.value)).toEqual(['browser', 'searxng', 'brave'])
    fireEvent.change(select, { target: { value: 'brave' } })
    expect(mockSetField).toHaveBeenCalledWith('search_provider', 'brave')
  })

  it('takes a Brave API key, and says one is stored without showing it', () => {
    currentSettings = { ...BASE_SETTINGS, brave_api_key: '••••••••', brave_api_key_set: true } as typeof BASE_SETTINGS
    renderAt('tools')
    const key = screen.getByLabelText(/brave api key/i) as HTMLInputElement
    expect(key.type).toBe('password')
    expect(screen.getByText(/a key is stored/i)).toBeTruthy()
    fireEvent.change(key, { target: { value: 'BSA-new' } })
    expect(mockSetField).toHaveBeenCalledWith('brave_api_key', 'BSA-new')
  })

  it('choosing Brave without a key says the others will be used', () => {
    currentSettings = { ...BASE_SETTINGS, search_provider: 'brave', brave_api_key: '' } as typeof BASE_SETTINGS
    renderAt('tools')
    expect(screen.getByText(/without a key/i)).toBeTruthy()
  })
})

// Several model servers. The primary row is today's connection (provider presets, address, key); the
// others are added below it, and each has its own number of parallel calls.
describe('SettingsPanel — model servers', () => {
  const MASK = '••••••••'
  const TWO = {
    ...BASE_SETTINGS,
    model_servers: [
      { id: 'primary', name: 'Primary', base_url: BASE_SETTINGS.base_url, api_key: '', api_key_set: false, parallel: 1 },
      { id: 'mac', name: 'Mac Studio', base_url: 'http://mac:8000/v1', api_key: MASK, api_key_set: true, parallel: 8 },
    ],
  }
  const primaryKey = `${BASE_SETTINGS.base_url}\n${BASE_SETTINGS.api_key}`

  it('marks the first server Primary and offers no way to remove it', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    renderAt('servers')
    expect(screen.getByText('Primary', { selector: '[data-primary-badge]' })).toBeTruthy()
    const removes = screen.getAllByRole('button', { name: /remove server/i })
    expect(removes.length).toBe(1)                      // only Mac Studio's
    fireEvent.click(removes[0])
    expect(mockRemoveServer).toHaveBeenCalledWith(1)
    expect(mockRemoveServer).not.toHaveBeenCalledWith(0)
  })

  it('every added server offers the provider list, and picking one fills its address', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    renderAt('servers')
    const pickers = screen.getAllByRole('combobox', { name: /provider/i }) as HTMLSelectElement[]
    expect(pickers.length).toBe(2)                         // the primary's and Mac Studio's
    fireEvent.change(pickers[1], { target: { value: 'ollama' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'base_url', 'http://localhost:11434/v1')
    expect(mockUpdateServer).not.toHaveBeenCalledWith(1, 'name', expect.anything())   // named already
  })

  it('a new, unnamed server takes the provider\'s name; Custom fills nothing', () => {
    currentSettings = {
      ...TWO,
      model_servers: [TWO.model_servers[0],
        { id: 'new1', name: '', base_url: '', api_key: '', api_key_set: false, parallel: 1 }],
    } as typeof BASE_SETTINGS
    renderAt('servers')
    const picker = screen.getAllByRole('combobox', { name: /provider/i })[1] as HTMLSelectElement
    fireEvent.change(picker, { target: { value: 'llamacpp' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'base_url', 'http://localhost:8080/v1')
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'name', 'llama.cpp')
    mockUpdateServer.mockClear()
    fireEvent.change(picker, { target: { value: 'custom' } })
    expect(mockUpdateServer).not.toHaveBeenCalled()
  })

  it('typing a new server\'s name keeps the same input (focus is not lost per keystroke)', () => {
    const row = { id: 'server', ui_key: 'row-1', name: '', base_url: '', api_key: '', api_key_set: false, parallel: 1 }
    currentSettings = { ...TWO, model_servers: [TWO.model_servers[0], row] } as typeof BASE_SETTINGS
    const { rerender } = renderAt('servers')
    const before = screen.getAllByRole('textbox', { name: /server name/i })[1]
    // the store re-derives a fresh server's id from its name on every keystroke
    currentSettings = { ...TWO, model_servers: [TWO.model_servers[0], { ...row, id: 'm', name: 'M' }] } as typeof BASE_SETTINGS
    rerender(<SettingsPanel />)
    const after = screen.getAllByRole('textbox', { name: /server name/i })[1]
    expect(after).toBe(before)
  })

  it('adds a server', () => {
    renderAt('servers')
    fireEvent.click(screen.getByRole('button', { name: /add server/i }))
    expect(mockAddServer).toHaveBeenCalled()
  })

  it('edits another server\'s name and address', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    renderAt('servers')
    fireEvent.change(screen.getByDisplayValue('Mac Studio'), { target: { value: 'Mac' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'name', 'Mac')
    fireEvent.change(screen.getByDisplayValue('http://mac:8000/v1'), { target: { value: 'http://mac:9000/v1' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'base_url', 'http://mac:9000/v1')
  })

  it('keeps parallel calls between 1 and 16, and says what the number means', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    renderAt('servers')
    const fields = screen.getAllByRole('spinbutton', { name: /parallel calls/i }) as HTMLInputElement[]
    expect(fields.map((f) => f.value)).toEqual(['1', '8'])
    expect(fields[0].min).toBe('1')
    expect(fields[0].max).toBe('16')
    fireEvent.change(fields[1], { target: { value: '40' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'parallel', 16)
    fireEvent.change(fields[0], { target: { value: '0' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(0, 'parallel', 1)
    expect(screen.getAllByText(/1 for LM Studio\/Ollama; vLLM: its MAX_NUM_SEQS/).length).toBeGreaterThan(0)
  })

  it('a stored key reads "stored — type to replace", and typing replaces it', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    renderAt('servers')
    const key = screen.getByPlaceholderText(/stored — type to replace/i) as HTMLInputElement
    expect(key.value).toBe('')                          // the mask itself is never shown as if typed
    fireEvent.change(key, { target: { value: 'sk-new' } })
    expect(mockUpdateServer).toHaveBeenCalledWith(1, 'api_key', 'sk-new')
  })

  it('the primary\'s stored key reads "stored — type to replace"', () => {
    currentSettings = { ...BASE_SETTINGS, api_key: MASK, api_key_set: true } as typeof BASE_SETTINGS
    renderAt('servers')
    const key = screen.getByLabelText(/api key \(optional/i) as HTMLInputElement
    expect(key.value).toBe('')
    expect(key.placeholder).toMatch(/stored — type to replace/i)
    fireEvent.change(key, { target: { value: 'sk-new' } })
    expect(mockSetField).toHaveBeenCalledWith('api_key', 'sk-new')
  })

  it('emptying what was typed over a stored key keeps the stored key instead of wiping it', () => {
    currentSettings = { ...BASE_SETTINGS, api_key: 'sk-half', api_key_set: true } as typeof BASE_SETTINGS
    renderAt('servers')
    fireEvent.change(screen.getByLabelText(/api key \(optional/i), { target: { value: '' } })
    expect(mockSetField).toHaveBeenLastCalledWith('api_key', MASK)
  })

  it('removing a stored key is its own action', () => {
    currentSettings = { ...BASE_SETTINGS, api_key: MASK, api_key_set: true } as typeof BASE_SETTINGS
    renderAt('servers')
    fireEvent.click(screen.getByRole('button', { name: /remove key/i }))
    expect(mockSetField).toHaveBeenCalledWith('api_key', '')
  })

  it('a role picker lists models under their server and stores the other server\'s qualified', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    currentModels = ['qwen', 'qwen-8b']
    currentModelsFor = primaryKey
    currentServerModels = { mac: { models: ['glm-big'], for: 'http://mac:8000/v1\n' + MASK } }
    renderAt('servers')
    const execution = screen.getAllByRole('combobox').find((el) =>
      (el as HTMLSelectElement).closest('[data-role-field="execution_model"]')) as HTMLSelectElement
    const groups = [...execution.querySelectorAll('optgroup')]
    expect(groups.map((g) => g.label)).toEqual(['Primary', 'Mac Studio'])
    expect([...groups[1].querySelectorAll('option')].map((o) => o.textContent)).toEqual(['glm-big'])
    fireEvent.change(execution, { target: { value: 'mac::glm-big' } })
    expect(mockSetField).toHaveBeenCalledWith('execution_model', 'mac::glm-big')
    fireEvent.change(execution, { target: { value: 'qwen-8b' } })
    expect(mockSetField).toHaveBeenCalledWith('execution_model', 'qwen-8b')      // the primary's: unqualified
  })

  it('a stored model on a server that is gone says so instead of changing', () => {
    currentSettings = { ...TWO, execution_model: 'pc::llama' } as typeof BASE_SETTINGS
    currentModels = ['qwen']
    currentModelsFor = primaryKey
    renderAt('servers')
    const opt = screen.getByRole('option', { name: /llama.*\(missing server\)/ }) as HTMLOptionElement
    expect(opt.value).toBe('pc::llama')
    expect(opt.selected).toBe(true)
  })

  it('lists another server\'s models on request', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    renderAt('servers')
    fireEvent.click(screen.getByRole('button', { name: /list models/i }))
    expect(mockRefreshServer).toHaveBeenCalledWith('mac')
  })
})

// Ruling: "one model for everything" still lets a role run on ANOTHER server — GLM as the one model
// on the primary, Verification on Qwen on a second machine. The main server's own models are not
// offered there: single-model mode collapses them onto the main model anyway.
describe('SettingsPanel — one model, and a role on another server', () => {
  const MASK = '••••••••'
  const TWO = {
    ...BASE_SETTINGS,
    model: 'glm',
    single_model: true,
    model_servers: [
      { id: 'primary', name: 'Primary', base_url: BASE_SETTINGS.base_url, api_key: '', parallel: 1 },
      { id: 'mac', name: 'Mac Studio', base_url: 'http://mac:8000/v1', api_key: MASK, api_key_set: true, parallel: 8 },
    ],
  }
  const primaryKey = `${BASE_SETTINGS.base_url}\n${BASE_SETTINGS.api_key}`
  const roleSelect = (field: string) =>
    document.querySelector(`[data-role-field="${field}"] select`) as HTMLSelectElement

  it('offers "Same as the main model" and only the other servers\' models', () => {
    currentSettings = TWO as typeof BASE_SETTINGS
    currentModels = ['glm', 'glm-air']
    currentModelsFor = primaryKey
    currentServerModels = { mac: { models: ['qwen-big'], for: 'http://mac:8000/v1\n' + MASK, ok: true, msg: '' } }
    renderAt('servers')
    const sel = roleSelect('verification_model')
    expect(sel.disabled).toBe(false)
    expect(sel.value).toBe('')
    expect(sel.options[0].textContent).toBe('Same as the main model')
    expect([...sel.options].map((o) => o.value)).toEqual(['', 'mac::qwen-big'])
    expect([...sel.querySelectorAll('optgroup')].map((g) => g.label)).toEqual(['Mac Studio'])
    fireEvent.change(sel, { target: { value: 'mac::qwen-big' } })
    expect(mockSetField).toHaveBeenCalledWith('verification_model', 'mac::qwen-big')
    expect(screen.getByText('One model on the main server; a role can still use a model on another server.')).toBeTruthy()
  })

  it('choosing "Same as the main model" stores nothing', () => {
    currentSettings = { ...TWO, execution_model: 'mac::qwen-big' } as typeof BASE_SETTINGS
    currentServerModels = { mac: { models: ['qwen-big'], for: 'http://mac:8000/v1\n' + MASK, ok: true, msg: '' } }
    renderAt('servers')
    const sel = roleSelect('execution_model')
    expect(sel.disabled).toBe(false)
    expect(sel.value).toBe('mac::qwen-big')
    fireEvent.change(sel, { target: { value: '' } })
    expect(mockSetField).toHaveBeenCalledWith('execution_model', '')
  })

  it('with the main model on the other server, the primary\'s models are the ones offered — qualified', () => {
    currentSettings = { ...TWO, model: 'mac::qwen-big' } as typeof BASE_SETTINGS
    currentModels = ['glm']
    currentModelsFor = primaryKey
    currentServerModels = { mac: { models: ['qwen-big'], for: 'http://mac:8000/v1\n' + MASK, ok: true, msg: '' } }
    renderAt('servers')
    expect([...roleSelect('verification_model').options].map((o) => o.value)).toEqual(['', 'primary::glm'])
  })

  it('a role name that single-model mode collapses says so rather than posing as a choice', () => {
    currentSettings = { ...TWO, verification_model: 'glm-air' } as typeof BASE_SETTINGS
    renderAt('servers')
    const sel = roleSelect('verification_model')
    expect(sel.value).toBe('glm-air')
    expect(sel.selectedOptions[0].textContent).toMatch(/runs as the main model/i)
  })

  it('a role on a server that is gone still reads "(missing server)"', () => {
    currentSettings = { ...TWO, verification_model: 'pc::llama' } as typeof BASE_SETTINGS
    renderAt('servers')
    const sel = roleSelect('verification_model')
    expect(sel.value).toBe('pc::llama')
    expect(sel.selectedOptions[0].textContent).toMatch(/\(missing server\)/)
  })
})

describe('SettingsPanel — the Brave key is masked like every key', () => {
  it('a stored Brave key reads "stored — type to replace"; typing replaces it, emptying keeps it', () => {
    currentSettings = { ...BASE_SETTINGS, brave_api_key: '••••••••', brave_api_key_set: true } as typeof BASE_SETTINGS
    renderAt('tools')
    const key = screen.getByLabelText(/brave api key/i) as HTMLInputElement
    expect(key.value).toBe('')                     // the mask is not text a person can type onto
    expect(key.placeholder).toMatch(/stored — type to replace/i)
    fireEvent.change(key, { target: { value: 'BSA-new' } })
    expect(mockSetField).toHaveBeenCalledWith('brave_api_key', 'BSA-new')
  })

  it('emptying what was typed over a stored Brave key keeps the stored key', () => {
    currentSettings = { ...BASE_SETTINGS, brave_api_key: 'BSA-ha', brave_api_key_set: true } as typeof BASE_SETTINGS
    renderAt('tools')
    fireEvent.change(screen.getByLabelText(/brave api key/i), { target: { value: '' } })
    expect(mockSetField).toHaveBeenLastCalledWith('brave_api_key', '••••••••')
  })
})

describe('SettingsPanel — Appearance (redesign A1 Task 5)', () => {
  beforeEach(() => {
    delete document.documentElement.dataset.theme
    delete document.documentElement.dataset.motion
  })

  it('renders one swatch option per theme, named', () => {
    renderAt('appearance')
    for (const theme of THEMES) expect(screen.getByRole('button', { name: theme.name })).toBeTruthy()
  })

  it('marks the default theme active when nothing is saved yet', () => {
    renderAt('appearance')
    const def = THEMES.find((t) => t.id === DEFAULT_THEME_ID)!
    expect(screen.getByRole('button', { name: def.name }).getAttribute('aria-pressed')).toBe('true')
    const other = THEMES.find((t) => t.id !== DEFAULT_THEME_ID)!
    expect(screen.getByRole('button', { name: other.name }).getAttribute('aria-pressed')).toBe('false')
  })

  it('marks the saved theme active, not the default', () => {
    currentSettings = { ...BASE_SETTINGS, ui_theme: 'nord' } as typeof BASE_SETTINGS
    renderAt('appearance')
    expect(screen.getByRole('button', { name: 'Nord' }).getAttribute('aria-pressed')).toBe('true')
    const def = THEMES.find((t) => t.id === DEFAULT_THEME_ID)!
    expect(screen.getByRole('button', { name: def.name }).getAttribute('aria-pressed')).toBe('false')
  })

  it('choosing a theme applies it immediately (live preview) and calls setField to save it', () => {
    renderAt('appearance')
    const nord = THEMES.find((t) => t.id === 'nord')!
    fireEvent.click(screen.getByRole('button', { name: nord.name }))
    expect(document.documentElement.dataset.theme).toBe('nord')
    expect(document.documentElement.style.getPropertyValue('--bg')).toBe(nord.tokens['--bg'])
    expect(mockSetField).toHaveBeenCalledWith('ui_theme', 'nord')
  })

  it('renders the three motion options with their one-line hints', () => {
    renderAt('appearance')
    expect(screen.getByText(/no loops, instant entrances/)).toBeTruthy()
    expect(screen.getByText(/the pixel field and every animation/)).toBeTruthy()
    expect(screen.getByText(/nothing moves/)).toBeTruthy()
  })

  it('defaults to "full" checked when nothing is saved yet', () => {
    renderAt('appearance')
    const radios = screen.getAllByRole('radio') as HTMLInputElement[]
    const full = radios.find((r) => r.parentElement?.textContent?.startsWith('full'))!
    expect(full.checked).toBe(true)
  })

  it('choosing a motion level calls setField', () => {
    renderAt('appearance')
    const radios = screen.getAllByRole('radio') as HTMLInputElement[]
    const reduced = radios.find((r) => r.parentElement?.textContent?.startsWith('reduced'))!
    fireEvent.click(reduced)
    expect(mockSetField).toHaveBeenCalledWith('ui_motion', 'reduced')
  })

  // Appearance is not part of the connection form: a pick is saved the moment it is made, through
  // its own narrow endpoint, and never waits for (or triggers) the Connection section's Save.
  it('choosing a theme saves it at once through the appearance endpoint — no Save needed', async () => {
    renderAt('appearance')
    fireEvent.click(screen.getByRole('button', { name: 'Nord' }))
    await waitFor(() => expect(api.saveAppearance).toHaveBeenCalledWith({ ui_theme: 'nord' }))
    expect(api.saveSettings).not.toHaveBeenCalled()
  })

  it('a theme that could not be saved is rolled back, and a typed toast says so', async () => {
    vi.mocked(api.saveAppearance).mockResolvedValueOnce({ ok: false, error: 'boom' })
    renderAt('appearance')
    fireEvent.click(screen.getByRole('button', { name: 'Nord' }))
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith(expect.stringMatching(/theme/i), 'error'))
    expect(document.documentElement.dataset.theme).toBe(DEFAULT_THEME_ID)
    expect(mockSetField).toHaveBeenLastCalledWith('ui_theme', DEFAULT_THEME_ID)
  })

  it('a theme save that throws (network down) is rolled back too', async () => {
    currentSettings = { ...BASE_SETTINGS, ui_theme: 'gruvbox-dark' } as typeof BASE_SETTINGS
    vi.mocked(api.saveAppearance).mockRejectedValueOnce(new Error('offline'))
    renderAt('appearance')
    fireEvent.click(screen.getByRole('button', { name: 'Nord' }))
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith(expect.stringMatching(/theme/i), 'error'))
    expect(document.documentElement.dataset.theme).toBe('gruvbox-dark')
    expect(mockSetField).toHaveBeenLastCalledWith('ui_theme', 'gruvbox-dark')
  })

  it('choosing a motion level saves it at once — no Save needed', async () => {
    renderAt('appearance')
    const group = screen.getByRole('group', { name: /motion/i })
    fireEvent.click(within(group).getByRole('radio', { name: /^off/ }))
    await waitFor(() => expect(api.saveAppearance).toHaveBeenCalledWith({ ui_motion: 'off' }))
    expect(api.saveSettings).not.toHaveBeenCalled()
  })

  it('a motion level that could not be saved is rolled back, and a typed toast says so', async () => {
    currentSettings = { ...BASE_SETTINGS, ui_motion: 'reduced' } as typeof BASE_SETTINGS
    vi.mocked(api.saveAppearance).mockResolvedValueOnce({ ok: false, error: 'boom' })
    renderAt('appearance')
    fireEvent.click(within(screen.getByRole('group', { name: /motion/i })).getByRole('radio', { name: /^off/ }))
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith(expect.stringMatching(/motion/i), 'error'))
    expect(mockSetField).toHaveBeenLastCalledWith('ui_motion', 'reduced')
  })

  it('names its two choices as groups for a screen reader', () => {
    renderAt('appearance')
    const themes = screen.getByRole('group', { name: /theme/i })
    for (const theme of THEMES) expect(within(themes).getByRole('button', { name: theme.name })).toBeTruthy()
    expect(within(screen.getByRole('group', { name: /motion/i })).getAllByRole('radio')).toHaveLength(3)
  })

  it('a theme option changes colour in steps (g-press), not a smooth transition', () => {
    renderAt('appearance')
    const nord = screen.getByRole('button', { name: 'Nord' })
    expect(nord.className).toMatch(/\bg-press\b/)
    expect(nord.className).not.toMatch(/\btransition-colors\b/)
  })

  describe('when the system asks for reduced motion', () => {
    const stub = (matches: boolean) => {
      window.matchMedia = vi.fn((q: string) => ({
        matches: matches && q === '(prefers-reduced-motion: reduce)', media: q,
        addEventListener: vi.fn(), removeEventListener: vi.fn(),
      })) as unknown as typeof window.matchMedia
    }
    afterEach(() => { delete (window as { matchMedia?: unknown }).matchMedia })
    const NOTE = 'Your system asks for reduced motion — it is applied.'

    it('says so under a "full" choice', () => {
      stub(true)
      currentSettings = { ...BASE_SETTINGS, ui_motion: 'full' } as typeof BASE_SETTINGS
      renderAt('appearance')
      expect(screen.getByText(NOTE)).toBeTruthy()
    })

    it('says nothing when the choice is already reduced or off, or the system asks for nothing', () => {
      stub(true)
      currentSettings = { ...BASE_SETTINGS, ui_motion: 'off' } as typeof BASE_SETTINGS
      const { unmount } = renderAt('appearance')
      expect(screen.queryByText(NOTE)).toBeNull()
      unmount()
      stub(false)
      currentSettings = { ...BASE_SETTINGS, ui_motion: 'full' } as typeof BASE_SETTINGS
      renderAt('appearance')
      expect(screen.queryByText(NOTE)).toBeNull()
    })
  })
})

// ---- the shell: five sections behind a menu -----------------------------------------------------

describe('SettingsPanel — the menu', () => {
  const NAMES = ['Servers & models', 'The agent', 'Tools', 'Access & devices', 'Appearance']

  it('shows the five sections, the first open when no section is named', () => {
    render(<SettingsPanel />)
    const nav = screen.getByRole('navigation', { name: /settings sections/i })
    expect(within(nav).getAllByRole('button').map((b) => b.textContent?.trim())).toEqual(NAMES)
    expect(within(nav).getByRole('button', { name: 'Servers & models' }).getAttribute('aria-current')).toBe('page')
    expect(screen.getByRole('heading', { name: 'Servers & models' })).toBeTruthy()
  })

  it('opens one section at a time, and names it in the address', () => {
    render(<SettingsPanel />)
    const nav = screen.getByRole('navigation', { name: /settings sections/i })
    fireEvent.click(within(nav).getByRole('button', { name: 'Tools' }))
    expect(screen.getByRole('heading', { name: 'Tools' })).toBeTruthy()
    expect(screen.getByLabelText(/browser vision/i)).toBeTruthy()
    expect(screen.queryByLabelText(/use one model for everything/i)).toBeNull()
    expect(window.location.hash).toBe('#tools')
  })

  it.each([
    ['servers', /use one model for everything/i],
    ['agent', /approval mode/i],
    ['tools', /browser vision/i],
    ['access', /allow access from the network/i],
    ['appearance', /^Nord$/],
  ] as const)('a deep link #%s opens that section', (section, control) => {
    renderAt(section)
    expect(screen.getAllByText(control).length).toBeGreaterThan(0)
  })

  it('an unknown section in the address opens the first', () => {
    window.location.hash = '#sampling'
    render(<SettingsPanel />)
    expect(screen.getByRole('heading', { name: 'Servers & models' })).toBeTruthy()
  })

  it('offers the sections as a list on a narrow screen too', () => {
    render(<SettingsPanel />)
    const pick = screen.getByLabelText('Settings section') as HTMLSelectElement
    fireEvent.change(pick, { target: { value: 'agent' } })
    expect(screen.getByRole('heading', { name: 'The agent' })).toBeTruthy()
  })
})

describe('SettingsPanel — each section saves itself', () => {
  it('Save is off until something in the section changed', () => {
    renderAt('agent')
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("another section's edit does not turn this one's Save on", () => {
    currentDirty = ['browser_vision']
    renderAt('agent')
    expect((screen.getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it("saves only the section's own keys", async () => {
    currentDirty = ['approve_risky']
    renderAt('agent')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(mockSaveSection).toHaveBeenCalled())
    const [keys, opts] = mockSaveSection.mock.calls[0] as unknown as [string[], { servers?: boolean }]
    expect(keys).toContain('approve_risky')
    expect(keys).toContain('loop_nudge')
    expect(keys).not.toContain('browser_vision')
    expect(opts?.servers).toBeFalsy()
  })

  it('the servers section saves the servers with it', async () => {
    currentDirty = ['model_servers']
    renderAt('servers')
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(mockSaveSection).toHaveBeenCalled())
    const [keys, opts] = mockSaveSection.mock.calls[0] as unknown as [string[], { servers?: boolean }]
    expect(keys).toContain('model')
    expect(opts?.servers).toBe(true)
  })

  it('appearance and access have no section Save: they save as they go', () => {
    renderAt('appearance')
    expect(screen.queryByRole('button', { name: 'Save' })).toBeNull()
  })
})

describe('SettingsPanel — what the model server decides is not here', () => {
  it.each(['servers', 'agent', 'tools', 'access', 'appearance'] as const)('%s shows none of it', (section) => {
    renderAt(section)
    for (const gone of [/sampling profiles/i, /thinking depth/i, /context window for this model/i,
                        /kv cache pool/i, /large-model mode/i, /strict tool grammar/i,
                        /reasoning cap/i, /^Orchestrator$/, /^Advanced$/]) {
      expect(screen.queryByText(gone)).toBeNull()
    }
  })
})
