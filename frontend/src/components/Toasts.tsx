import { useToasts, type ToastType } from '../store/toasts'
import { Icon } from './Icon'

// One leading character, as every row in the app has (lib/status.ts): ✓ done, ✗ failed, › said.
const STYLE: Record<ToastType, { glyph: string; cls: string }> = {
  success: { glyph: '✓', cls: 'text-[var(--success)]' },
  error: { glyph: '✗', cls: 'text-[var(--danger)]' },
  info: { glyph: '›', cls: 'text-[var(--accent)]' },
  warning: { glyph: '!', cls: 'text-[var(--warning)]' },
}

export function Toasts() {
  const { toasts, dismiss } = useToasts()
  return (
    <div className="fixed bottom-10 right-4 flex flex-col gap-2 z-50" role="status" aria-live="polite">
      {/* An error stays until it is dismissed (store/toasts.ts) — long failure text wraps rather
          than being cut off, because the useful part is usually at the end. */}
      {toasts.map((t) => {
        const s = STYLE[t.type]
        return (
          <div
            key={t.id}
            data-toast={t.type}
            className="g-glitch-in flex items-center gap-2 bg-[var(--panel)] border border-[var(--border-soft)] text-[var(--text)] text-[13px] px-3 py-2 cursor-pointer"
            onClick={() => dismiss(t.id)}
          >
            <span aria-hidden="true" className={`shrink-0 ${s.cls}`}>{s.glyph}</span>
            <span className="whitespace-pre-wrap break-words max-w-[28rem]">{t.text}</span>
            {(t.type === 'error' || t.type === 'warning') && (
              // An error or warning waits to be read, so it needs a way out that is visible rather
              // than folklore — the whole card is still clickable, this just says so.
              <span aria-hidden className="shrink-0 opacity-60"><Icon name="x" size={12} /></span>
            )}
          </div>
        )
      })}
    </div>
  )
}
