import { useRef, useState, useEffect } from 'react'
import { Button } from './ui'
import { useClarify } from '../store/clarify'
import { canSubmitAnswer } from '../lib/clarifyAnswer'

// A pending clarify question rendered inline in the conversation (main window). Single-choice options
// answer on click; multi-choice options toggle and are submitted together (plus any free text) with the
// Answer button — so questions like "which features?" let the user pick several.
//
// The card waits the way the Terminal Night artboard draws it (redesign A2): a warn border that
// blinks (g-wait) for as long as it is on screen — it is removed the moment it is answered. The
// options are ghost buttons: none of them is filled, because nothing here says which one Glyph would
// pick, and a filled first option would claim a recommendation that was never made. The decision
// that sends is the warn-filled one.
export function ClarifyPrompt({ id, question, options = [], multi = false }: { id: string; question: string; options?: string[]; multi?: boolean }) {
  const [text, setText] = useState('')
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const taRef = useRef<HTMLTextAreaElement>(null)

  // Grow the textarea with its content (up to a cap) so a long answer isn't cramped.
  useEffect(() => {
    const el = taRef.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, 280)}px`
  }, [text])

  const toggle = (option: string) =>
    setSelected((prev) => {
      const next = new Set(prev)
      next.has(option) ? next.delete(option) : next.add(option)
      return next
    })

  // Multi: combine the ticked options with any free text. Single: just the free text.
  const canSubmit = multi ? (selected.size > 0 || canSubmitAnswer(text)) : canSubmitAnswer(text)
  const submit = () => {
    if (!canSubmit) return
    if (multi) {
      const parts = [...selected]
      if (text.trim()) parts.push(text.trim())
      useClarify.getState().answer(id, parts.join(', '))
    } else {
      useClarify.getState().answer(id, text.trim())
    }
  }

  return (
    // Capped in height with only the question text scrolling, as AreaPrompt: the card sits outside the
    // conversation's scroller, so a long question (a whole plan to confirm) pushed the options and the
    // Answer button below the window.
    <div className="g-wait max-w-[760px] max-h-[60vh] flex flex-col gap-2 border border-[var(--warn-border)] bg-[var(--panel)] px-3.5 py-3">
      <div className="flex items-center gap-2 text-xs font-medium text-[var(--warn)]">
        <span aria-hidden="true">?</span>
        {multi ? 'Question — pick any that apply' : 'Question — write your answer'}
      </div>
      <div data-clarify-question="" className="min-h-0 overflow-y-auto pr-1 text-sm whitespace-pre-wrap leading-relaxed text-[var(--text)]">{question}</div>
      {options.length > 0 && (
        <div className="shrink-0 flex flex-wrap gap-2">
          {options.map((option) => {
            const isSel = selected.has(option)
            return (
              <Button
                key={option}
                variant={multi && isSel ? 'primary' : 'subtle'}
                size="sm"
                onClick={() => (multi ? toggle(option) : useClarify.getState().answer(id, option))}
              >
                {multi ? `${isSel ? '☑' : '☐'} ${option}` : option}
              </Button>
            )
          })}
        </div>
      )}
      <textarea
        ref={taRef}
        autoFocus
        className="shrink-0 w-full rounded-lg bg-[var(--bg)] px-3 py-2 text-sm leading-relaxed outline-none border border-[var(--border-soft)] focus:border-[var(--accent)] placeholder:text-[var(--faint)] resize-none"
        rows={3}
        placeholder={options.length > 0 ? '…or write your own answer' : 'Your answer… (Enter to send, Shift+Enter for new line)'}
        value={text}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault()
            submit()
          }
        }}
      />
      <div className="shrink-0 flex justify-end">
        <Button size="sm" variant="warn" onClick={submit} disabled={!canSubmit}>
          Answer{multi && selected.size > 0 ? ` (${selected.size})` : ''}
        </Button>
      </div>
    </div>
  )
}
