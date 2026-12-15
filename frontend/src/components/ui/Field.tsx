import type { InputHTMLAttributes, ReactNode, SelectHTMLAttributes, TextareaHTMLAttributes } from 'react'
import { forwardRef } from 'react'

/**
 * The one input frame (Terminal Night): a 1px --border-soft rule on the dark surface, the accent
 * as the border and ring when it has focus. The ring itself is the app-wide `:focus-visible`
 * outline in index.css (every text control matches it while focused); the border turning accent is
 * this frame's half. No padding or width here, so a call site's own sizing never fights it —
 * `Input`, `Textarea` and `Select` add the default padding.
 */
export const INPUT =
  'rounded-md bg-[var(--sidebar)] border border-[var(--border-soft)] text-[var(--text)] ' +
  'placeholder:text-[var(--faint)] focus:border-[var(--accent)]'

const PAD = 'w-full px-2 py-1 text-xs'

export function Input({ className = '', ...rest }: InputHTMLAttributes<HTMLInputElement>) {
  return <input className={`${INPUT} ${PAD} ${className}`} {...rest} />
}

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement>>(
  function Textarea({ className = '', ...rest }, ref) {
    return <textarea ref={ref} className={`${INPUT} ${PAD} ${className}`} {...rest} />
  })

export function Select({ className = '', children, ...rest }: SelectHTMLAttributes<HTMLSelectElement>) {
  return <select className={`${INPUT} ${PAD} ${className}`} {...rest}>{children}</select>
}

// Labeled control wrapper: consistent label/hint typography around any input/textarea/select.
export function Field({
  label,
  hint,
  children,
}: { label: string; hint?: ReactNode; children: ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1 block text-[11px] text-[var(--muted)]">{label}</span>
      {children}
      {hint && <span className="mt-1 block text-[10px] text-[var(--faint)]">{hint}</span>}
    </label>
  )
}
