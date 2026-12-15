import { useState } from 'react'
import { Button, Card, INPUT, PanelHeader } from './ui'
import { Icon } from './Icon'
import { useToasts } from '../store/toasts'
import { api } from '../lib/api'

const STAGES = ['Describe', 'Interview & Spec', 'Plan', 'Run'] as const

const EXAMPLE = `A classic 2D Super Mario-style platformer with 8 worlds and 4 levels per world, pixel art, 8-bit Web Audio sound effects, power-ups (mushroom, fire flower, star), secret pipes, and tight Nintendo-style jump physics.

Runs in the browser with HTML5 Canvas + TypeScript. No multiplayer or mobile controls.`

export function NewProjectFlow({ sessionId, onDone }: {
  sessionId: string | null
  onDone: () => void
}) {
  const [description, setDescription] = useState('')
  const [showExample, setShowExample] = useState(false)
  const [starting, setStarting] = useState(false)

  async function handleStart() {
    if (!sessionId || !description.trim()) return
    setStarting(true)
    try {
      await api.enqueueTask(
        sessionId,
        description.trim(),
        '',
        false,
        'grundig',
        true,
        'project-build',
      )
      useToasts.getState().push('Project planning started — answering questions in chat', 'success')
      onDone()
    } finally {
      setStarting(false)
    }
  }

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 min-h-0 overflow-y-auto">
      <PanelHeader title="New project">
        <Button variant="subtle" size="sm" onClick={onDone}>Close</Button>
      </PanelHeader>

      <div className="mx-auto w-full max-w-2xl px-6 py-6 space-y-5">
        <Stages current={0} />

        <Card className="p-5 space-y-3">
          <div>
            <h2 className="text-[15px] font-bold">What are you building?</h2>
            <p className="mt-1 text-xs" style={{ color: 'var(--muted)' }}>
              Describe your project in your own words. Glyph acts as a curious Project Lead — it
              will ask targeted questions to cover every corner and blind spot, build a living
              Project Spec with you, and then produce a complete validated plan before writing any
              code.
            </p>
          </div>
          <textarea
            autoFocus
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            rows={9}
            placeholder="Describe what you want to build, who it is for, and what quality means to you…"
            className={`${INPUT} w-full px-3 py-2 text-[13px] resize-y`}
          />
          <div>
            <button
              type="button"
              className="g-press text-[11px] underline text-[var(--faint)] hover:text-[var(--text)]"
              onClick={() => setShowExample((v) => !v)}
            >
              {showExample ? 'Hide example' : 'Show me a good example'}
            </button>
          </div>
          {showExample && (
            <pre className="text-[11px] whitespace-pre-wrap px-3 py-2 bg-[var(--bg)] text-[var(--muted)] border border-[var(--border)]">
              {EXAMPLE}
            </pre>
          )}
          <div>
            <Button
              variant="primary"
              size="md"
              disabled={!description.trim() || starting || !sessionId}
              onClick={handleStart}
            >
              <Icon name="play" size={12} />
              {starting ? 'Starting…' : 'Start planning'}
            </Button>
          </div>
        </Card>
      </div>
    </main>
  )
}

function Stages({ current }: { current: number }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
      {STAGES.map((s, i) => {
        const here = i === current
        const done = i < current
        const later = i > current
        return (
          <span key={s} className="flex items-center gap-1.5">
            <span
              className={`px-2 py-0.5 border ${here ? 'border-[var(--border-soft)]' : 'border-transparent'}`}
              style={
                here
                  ? { background: 'var(--accent-soft)', color: 'var(--accent-2)' }
                  : done
                  ? { color: 'var(--success)' }
                  : { color: later ? 'var(--faint)' : 'var(--muted)' }
              }
            >
              {done ? '✓ ' : ''}{s}
            </span>
            {i < STAGES.length - 1 && <span style={{ color: 'var(--faint)' }}>›</span>}
          </span>
        )
      })}
      <span className="w-full text-[10px] mt-0.5" style={{ color: 'var(--faint)' }}>
        The interview happens in chat; the live spec and task tree appear in the Plan tab.
      </span>
    </div>
  )
}
