import { useSettings } from '../../store/settings'
import { INPUT } from '../ui'
import { SkillArchive } from './parts'
import { SectionSave } from './SectionSave'
import { sectionById } from './sections'

const CHECK = 'flex items-center gap-2 text-sm min-h-[44px] md:min-h-0'
const BOX = 'w-5 h-5 md:w-4 md:h-4 shrink-0'
const NUMBER = `${INPUT} w-full md:w-24 px-2 py-2 min-h-[44px] md:min-h-0 md:py-1.5`

/** How Glyph works through a task: what it asks first, how far it goes, what it keeps. */
export function AgentSection() {
  const { settings, setField } = useSettings()
  return (
    <>
      <section className="space-y-3" aria-labelledby="settings-working">
        <h3 id="settings-working" className="eyebrow">Working</h3>

        <label className={CHECK}>
          <input type="checkbox" className={BOX} checked={settings.approve_risky}
                 onChange={(e) => setField('approve_risky', e.target.checked)} />
          Approval mode: ask before risky shell commands (rm -rf, sudo, …)
        </label>

        <label className="block text-sm">
          <span className="block mb-1">Max steps per task (0 = unlimited — run until complete)</span>
          <input type="number" min={0} className={NUMBER} value={settings.max_steps ?? 0}
                 onChange={(e) => setField('max_steps', parseInt(e.target.value, 10) || 0)} />
        </label>

        <label className={CHECK}>
          <input type="checkbox" className={BOX} checked={settings.auto_decompose ?? true}
                 onChange={(e) => setField('auto_decompose', e.target.checked)} />
          <span>
            <span className="font-medium">Auto-break-down large tasks</span>
            <span className="block text-xs text-[var(--faint)]">The orchestrator automatically splits tasks that look too big into smaller subtasks.</span>
          </span>
        </label>

        <label className={CHECK}>
          <input type="checkbox" className={BOX} checked={settings.verify_before_done ?? false}
                 onChange={(e) => setField('verify_before_done', e.target.checked)} />
          Start new chats with Verify on: the composer's Verify toggle begins enabled, so an independent sub-agent builds/tests/checks your changes before they are reported complete. Off by default — flip Verify on per message when you want it. Automated runs (improve fixes, plan steps) always verify regardless of this.
        </label>
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-learning">
        <h3 id="settings-learning" className="eyebrow">Learning</h3>

        <label className={CHECK}>
          <input type="checkbox" className={BOX} checked={settings.self_improve}
                 onChange={(e) => setField('self_improve', e.target.checked)} />
          Self-improvement: reflect after each task (learns skills/memory) — disable to save an extra LLM call per task
        </label>

        {/* The backend archived learned skills after 7 unused days, and no client could change
            the window or turn it off. 0 is off. */}
        <SkillArchive days={settings.skill_archive_days ?? 7}
                      onChange={(days) => setField('skill_archive_days', days)} />
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-loop-guards">
        <h3 id="settings-loop-guards" className="eyebrow">Loop guards</h3>

        <label className="block text-sm">
          <span className="block mb-1">Nudge after (turns)</span>
          <span className="block text-xs text-[var(--faint)] mb-1">Nudge the agent after this many stuck turns</span>
          <input type="number" min={1} className={NUMBER} value={settings.loop_nudge ?? 3}
                 onChange={(e) => setField('loop_nudge', Number(e.target.value))} />
        </label>

        <label className="block text-sm">
          <span className="block mb-1">Stop after (turns)</span>
          <span className="block text-xs text-[var(--faint)] mb-1">Stop after this many stuck turns — the limit in 'N/N' (must be ≥ Nudge)</span>
          <input type="number" min={settings.loop_nudge ?? 1} className={NUMBER} value={settings.loop_stop ?? 5}
                 onChange={(e) => setField('loop_stop', Number(e.target.value))} />
        </label>
      </section>

      <SectionSave section={sectionById('agent')} note="takes effect on the next task" />
    </>
  )
}
