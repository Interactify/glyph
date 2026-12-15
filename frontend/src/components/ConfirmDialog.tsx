import { useEffect } from 'react'
import { useConfirm } from '../store/confirm'
import { Button } from './ui'

// Single app-wide confirmation modal. Mounted once (in App); driven by the confirm store.
export function ConfirmDialog() {
  const { open, opts, respond, checked, setChecked } = useConfirm()

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      // A keystroke something else has already acted on is not an answer to this dialog. This
      // listener is on `window` and this Enter is a destructive "yes", so anything drawn on top of
      // the dialog — the command palette at z-[70] was the first, there will be others — sends its
      // keys straight through here on their way up. The overlay that owns the keystroke is
      // responsible for containing it (the palette does), and this is the second lock: an overlay
      // that merely calls `preventDefault`, as every one of them does, no longer confirms a
      // deletion nobody can see.
      if (e.defaultPrevented) return
      if (e.key === 'Escape') respond(false)
      if (e.key === 'Enter') respond(true)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, respond])

  if (!open || !opts) return null
  return (
    <div
      className="fixed inset-0 z-[60] flex items-center justify-center bg-black/60"
      onClick={() => respond(false)}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={opts.title}
        className="g-glitch-in w-[min(420px,90vw)] border border-[var(--border-soft)] bg-[var(--panel)] p-4"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="text-[15px] font-bold text-[var(--text)]">{opts.title}</div>
        {opts.body && <div className="mt-1.5 text-xs text-[var(--muted)]">{opts.body}</div>}
        {opts.checkbox && (
          <label className="mt-3 flex cursor-pointer items-start gap-2 text-xs text-[var(--text)]">
            <input
              type="checkbox"
              className="mt-0.5"
              checked={checked}
              onChange={(e) => setChecked(e.target.checked)}
            />
            <span>{opts.checkbox.label}</span>
          </label>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="subtle" onClick={() => respond(false)}>
            {opts.cancelLabel ?? 'Annullér'}
          </Button>
          <Button variant={opts.danger ? 'danger' : 'primary'} autoFocus onClick={() => respond(true)}>
            {opts.confirmLabel ?? 'OK'}
          </Button>
        </div>
      </div>
    </div>
  )
}
