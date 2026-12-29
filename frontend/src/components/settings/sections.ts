// The Settings sections: which keys each one owns. The one list both a section's Save (what it
// sends) and its dirty check (whether Save is on) read, so the two cannot disagree.
import type { LlmSettings } from '../../lib/api'
import type { IconName } from '../Icon'

export type SectionId = 'servers' | 'agent' | 'tools' | 'access' | 'appearance'

export type Section = {
  id: SectionId
  label: string
  icon: IconName
  /** One line under the section's heading. */
  blurb: string
  /** What its Save sends. Empty: the section saves as it goes (Appearance) or has its own actions
   *  (Access), and shows no Save. */
  keys: (keyof LlmSettings)[]
  /** Saves the server list and the primary's address and key with its keys. */
  servers?: boolean
}

export const SECTIONS: Section[] = [
  {
    id: 'servers', label: 'Servers & models', icon: 'window', servers: true,
    blurb: 'Where the models run, and which model does which job.',
    keys: ['model', 'decomposition_model', 'verification_model', 'execution_model',
           'worker_reasoning_effort', 'role_reasoning_effort',
           'utility_model', 'escalation_model', 'single_model', 'categories', 'model_routing'],
  },
  {
    id: 'agent', label: 'The agent', icon: 'activity',
    blurb: 'How Glyph works through a task: what it asks first, how far it goes, what it keeps.',
    keys: ['approve_risky', 'max_steps', 'auto_decompose', 'verify_before_done', 'self_improve',
           'skill_archive_days', 'loop_nudge', 'loop_stop'],
  },
  {
    id: 'tools', label: 'Tools', icon: 'code',
    blurb: 'What Glyph can reach beyond the files: the browser, search, images, video and more.',
    keys: ['browser_vision', 'stop_containers_on_quit', 'search_provider', 'brave_api_key', 'searxng_url', 'image_gen_enabled',
           'video_gen_enabled', 'godot_backend', 'godot_editor_autorestart', 'workspace'],
  },
  {
    id: 'access', label: 'Access & devices', icon: 'shield',
    blurb: 'Reaching Glyph from another machine, and your phone.',
    keys: [],
  },
  {
    id: 'appearance', label: 'Appearance', icon: 'skills',
    blurb: 'Saved the moment you pick it.',
    keys: [],
  },
]

/** The keys the servers section owns besides its listed ones. */
const SERVER_KEYS: (keyof LlmSettings)[] = ['base_url', 'api_key', 'model_servers']

export const sectionById = (id: SectionId): Section => SECTIONS.find((s) => s.id === id) ?? SECTIONS[0]

/** `#tools` → 'tools'; anything else → the first section. */
export function sectionFromHash(hash: string): SectionId {
  const id = hash.replace(/^#/, '')
  return SECTIONS.some((s) => s.id === id) ? (id as SectionId) : SECTIONS[0].id
}

/** Whether any of `dirty` belongs to `section`. */
export function sectionIsDirty(section: Section, dirty: readonly string[]): boolean {
  const owns = new Set<string>([...section.keys, ...(section.servers ? SERVER_KEYS : [])])
  return dirty.some((k) => owns.has(k))
}
