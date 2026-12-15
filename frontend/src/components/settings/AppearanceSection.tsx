import { useRef } from 'react'
import { api } from '../../lib/api'
import { useSettings } from '../../store/settings'
import { useToasts } from '../../store/toasts'
import { THEMES, DEFAULT_THEME_ID, applyTheme } from '../../themes'
import { useOsReducedMotion, type Motion } from '../../motion/useMotion'
import { MOTION_OPTIONS, ThemeOption, type Appearance } from './parts'

/** Theme and motion, saved the moment they are picked. */
export function AppearanceSection() {
  const { settings, setField } = useSettings()

  // Appearance is saved the moment it is picked (its own endpoint), never through a section's
  // Save. The screen changes first; a save that fails puts back what was there and says
  // so. Each field counts its picks, so a slow failure never rolls back over a newer pick.
  const osReducedMotion = useOsReducedMotion()
  const appearancePicks = useRef<Record<keyof Appearance, number>>({ ui_theme: 0, ui_motion: 0 })
  const persistAppearance = async (field: keyof Appearance, value: string, undo: () => void, what: string) => {
    const pick = ++appearancePicks.current[field]
    let error = ''
    try {
      const res = await api.saveAppearance({ [field]: value } as Appearance)
      if (!res?.ok) error = res?.error || 'the server refused it'
    } catch (e) {
      error = String((e as Error)?.message || e)
    }
    if (!error || pick !== appearancePicks.current[field]) return
    undo()
    useToasts.getState().push(`The ${what} could not be saved (${error}) — it is back to what it was`, 'error')
  }
  const pickTheme = (id: string) => {
    const prev = settings.ui_theme ?? DEFAULT_THEME_ID
    applyTheme(id)
    setField('ui_theme', id)
    void persistAppearance('ui_theme', id, () => { applyTheme(prev); setField('ui_theme', prev) }, 'theme')
  }
  const pickMotion = (value: Motion) => {
    const prev = settings.ui_motion ?? 'full'
    setField('ui_motion', value)
    void persistAppearance('ui_motion', value, () => setField('ui_motion', prev), 'motion setting')
  }

  return (
    <section className="space-y-4" aria-label="Appearance">
      <div>
        <span className="block text-xs text-[var(--muted)] mb-2" aria-hidden="true">Theme</span>
        <div role="group" aria-label="Theme" className="grid grid-cols-2 sm:grid-cols-3 gap-2">
          {THEMES.map((theme) => (
            <ThemeOption
              key={theme.id}
              theme={theme}
              active={(settings.ui_theme ?? DEFAULT_THEME_ID) === theme.id}
              // Live preview the instant it's picked (also kept live by useAppliedTheme, mounted
              // once in App, for every other way ui_theme can change), saved at once.
              onSelect={() => pickTheme(theme.id)}
            />
          ))}
        </div>
      </div>

      <fieldset className="border-0 p-0 m-0 min-w-0">
        <legend className="block text-xs text-[var(--muted)] mb-2 p-0">Motion</legend>
        <div className="space-y-2">
          {MOTION_OPTIONS.map((opt) => (
            <label key={opt.value} className="flex items-start gap-2 text-xs min-h-[44px] md:min-h-0">
              <input
                type="radio"
                name="ui_motion"
                className="mt-0.5 w-4 h-4 shrink-0"
                checked={(settings.ui_motion ?? 'full') === opt.value}
                onChange={() => pickMotion(opt.value)}
              />
              <span>
                <span className="text-[var(--text)]">{opt.value}</span>
                <span className="text-[var(--faint)]"> — {opt.hint}</span>
              </span>
            </label>
          ))}
        </div>
        {osReducedMotion && (settings.ui_motion ?? 'full') === 'full' && (
          <p className="mt-2 text-xs text-[var(--muted)]">Your system asks for reduced motion — it is applied.</p>
        )}
      </fieldset>
    </section>
  )
}
