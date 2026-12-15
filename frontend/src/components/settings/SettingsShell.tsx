import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { api } from '../../lib/api'
import { useSettings } from '../../store/settings'
import { Icon } from '../Icon'
import { INPUT, PanelHeader } from '../ui'
import { AccessSection } from './AccessSection'
import { AgentSection } from './AgentSection'
import { AppearanceSection } from './AppearanceSection'
import { SECTIONS, sectionById, sectionFromHash, type SectionId } from './sections'
import { ServersSection } from './ServersSection'
import { ToolsSection } from './ToolsSection'

const BODY: Record<SectionId, () => JSX.Element> = {
  servers: ServersSection,
  agent: AgentSection,
  tools: ToolsSection,
  access: AccessSection,
  appearance: AppearanceSection,
}

/** Settings: a fixed menu of five sections on the left (a list at the top on a phone), one section
 *  shown at a time. The address names the open section (`#tools`), so a notice can link straight to
 *  it, and each section keeps its own scroll position while another is open. */
export function SettingsShell() {
  const { load } = useSettings()
  const [open, setOpen] = useState<SectionId>(() => sectionFromHash(window.location.hash))
  const scroller = useRef<HTMLDivElement>(null)
  const scrolled = useRef<Partial<Record<SectionId, number>>>({})
  const [version, setVersion] = useState<{ commit: string; dirty: boolean } | null>(null)

  useEffect(() => { void load() }, [load])
  useEffect(() => { api.version().then(setVersion).catch(() => {}) }, [])

  const openRef = useRef(open)
  openRef.current = open
  const go = useCallback((id: SectionId) => {
    if (scroller.current) scrolled.current[openRef.current] = scroller.current.scrollTop
    setOpen(id)
    if (window.location.hash !== `#${id}`) {
      window.history.replaceState(window.history.state, '', `#${id}`)
    }
  }, [])

  // A link elsewhere in the app that changes the hash opens that section.
  useEffect(() => {
    const onHash = () => go(sectionFromHash(window.location.hash))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [go])

  useLayoutEffect(() => {
    if (scroller.current) scroller.current.scrollTop = scrolled.current[open] ?? 0
  }, [open])

  const section = sectionById(open)
  const Body = BODY[open]

  return (
    <main className="flex-1 flex flex-col min-w-0 min-h-0 bg-[var(--bg)] text-[var(--text)]">
      <PanelHeader title="Settings" />
      <div className="flex flex-1 min-h-0">
        <nav aria-label="Settings sections"
             className="hidden md:flex w-52 shrink-0 flex-col gap-0.5 border-r border-[var(--border)] p-2">
          {SECTIONS.map((s) => {
            const active = s.id === open
            return (
              <button
                key={s.id}
                type="button"
                aria-current={active ? 'page' : undefined}
                onClick={() => go(s.id)}
                className={`g-press flex items-center gap-2.5 rounded-md border-l-2 px-3 py-2 text-left text-sm ${
                  active
                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--text)]'
                    : 'border-transparent text-[var(--muted)] hover:bg-[var(--panel)] hover:text-[var(--text)]'
                }`}
              >
                <Icon name={s.icon} size={15}
                      className={active ? 'text-[var(--accent)] shrink-0' : 'text-[var(--faint)] shrink-0'} />
                <span className="truncate">{s.label}</span>
              </button>
            )
          })}
          {version && (
            <p className="mt-auto px-3 pt-4 text-[11px] text-[var(--faint)]">
              Version {version.commit}
              {version.dirty && ' · local changes'}
            </p>
          )}
        </nav>

        <div ref={scroller} className="flex-1 min-w-0 overflow-y-auto">
          <div className="md:hidden px-4 pt-4">
            <select
              aria-label="Settings section"
              className={`${INPUT} w-full px-2 py-2 min-h-[44px] text-sm`}
              value={open}
              onChange={(e) => go(e.target.value as SectionId)}
            >
              {SECTIONS.map((s) => <option key={s.id} value={s.id}>{s.label}</option>)}
            </select>
          </div>

          <div className="w-full max-w-2xl px-4 md:px-6 py-5 text-sm">
            <header className="mb-6">
              <h2 className="text-base font-semibold text-[var(--text)]">{section.label}</h2>
              <p className="mt-1 text-xs text-[var(--muted)]">{section.blurb}</p>
            </header>
            <Body key={open} />
            {version && (
              <p className="md:hidden pt-6 text-[11px] text-[var(--faint)]">
                Version {version.commit}
                {version.dirty && ' · local changes'}
              </p>
            )}
          </div>
        </div>
      </div>
    </main>
  )
}
