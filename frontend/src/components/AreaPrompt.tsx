import { useState } from 'react'
import { Button } from './ui'
import { useClarify } from '../store/clarify'
import { canSubmitAnswer } from '../lib/clarifyAnswer'

export type AreaQuestion = { question: string; options: string[]; recommended: string; multi?: boolean }

// One project area's questions as one card: every recommendation is pre-selected, so accepting them
// all is one click; any choice can be changed; or the person writes what they want instead.
// It waits like every question card (ClarifyPrompt): a blinking warn border (g-wait) until answered,
// and the warn-filled decision that sends.
export function AreaPrompt({ id, area, intro, questions, canSkip = false }: {
  id: string; area: string; intro: string; questions: AreaQuestion[]; canSkip?: boolean
}) {
  const [picked, setPicked] = useState<string[][]>(() => questions.map((q) => [q.recommended]))
  const [text, setText] = useState('')

  const choose = (qi: number, option: string, multi: boolean) =>
    setPicked((prev) => prev.map((sel, i) => {
      if (i !== qi) return sel
      if (!multi) return [option]
      return sel.includes(option) ? sel.filter((o) => o !== option) : [...sel, option]
    }))

  const unanswered = questions
    .map((q, i) => (picked[i].length === 0 ? q.question : null))
    .filter((q) => q !== null)

  const canSend = unanswered.length === 0

  const sendChoices = () => {
    if (!canSend) return
    const answers = questions.map((q, i) => ({ question: q.question, answer: picked[i].join(', ') }))
    useClarify.getState().answer(id, JSON.stringify({ answers }))
  }

  const sendSkipToPlan = () => {
    const answers = questions.map((q, i) => ({
      question: q.question,
      answer: picked[i].length > 0 ? picked[i].join(', ') : q.recommended,
    }))
    useClarify.getState().answer(id, JSON.stringify({ skip_to_plan: true, answers }))
  }

  return (
    // Capped in height with only the questions scrolling: the card sits between the conversation and
    // the composer, outside any scroller, so six questions with long options pushed "Send answers"
    // below the window where nothing could reach it.
    <div className="g-wait max-w-[760px] max-h-[60vh] flex flex-col gap-3 border border-[var(--warn-border)] bg-[var(--panel)] px-3.5 py-3">
      <div className="flex items-center gap-2 text-xs font-medium text-[var(--warn)]">
        <span aria-hidden="true">?</span>
        <span>{area}</span>
      </div>
      <div data-area-questions="" className="min-h-0 overflow-y-auto space-y-3 pr-1">
      {intro && <div className="text-sm leading-relaxed text-[var(--text)]">{intro}</div>}
      {questions.map((q, qi) => (
        <div key={qi} className="space-y-1.5">
          <div className="text-sm font-medium text-[var(--text)]">{q.question}</div>
          <div className="flex flex-wrap gap-2">
            {q.options.map((o) => {
              const on = picked[qi].includes(o)
              return (
                <Button key={o} size="sm" variant={on ? 'primary' : 'subtle'} onClick={() => choose(qi, o, !!q.multi)}>
                  {q.multi ? `${on ? '☑' : '☐'} ${o}` : o}
                  {o === q.recommended && <span className="ml-1 text-[10px] opacity-70">(recommended)</span>}
                </Button>
              )
            })}
          </div>
        </div>
      ))}
      </div>
      {unanswered.length > 0 && (
        <div className="text-xs text-[var(--faint)]">Need answers: {unanswered.join(', ')}</div>
      )}
      <div className="flex flex-wrap items-center justify-end gap-2">
        {canSkip && (
          <Button size="sm" variant="subtle" onClick={sendSkipToPlan}>
            Enough questions — make the plan
          </Button>
        )}
        <Button size="sm" variant="warn" onClick={sendChoices} disabled={!canSend}>Send answers</Button>
      </div>
      <textarea
        className="shrink-0 w-full rounded-lg bg-[var(--bg)] px-3 py-2 text-sm outline-none border border-[var(--border-soft)] focus:border-[var(--accent)] placeholder:text-[var(--faint)] resize-none"
        rows={2}
        placeholder="…or write what you want instead"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      {canSubmitAnswer(text) && (
        <div className="flex justify-end">
          <Button size="sm" variant="subtle"
                  onClick={() => useClarify.getState().answer(id, text.trim())}>Send text</Button>
        </div>
      )}
    </div>
  )
}
