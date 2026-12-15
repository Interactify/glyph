import { useState } from 'react'
import { Icon } from './Icon'

export function CopyBtn({ text, title = 'Copy' }: { text: string; title?: string }) {
  const [done, setDone] = useState(false)
  return (
    <button
      type="button"
      className="text-[var(--faint)] hover:text-[var(--text)]"
      title={title}
      aria-label={title}
      onClick={(e) => {
        e.stopPropagation()
        navigator.clipboard?.writeText(text)
        setDone(true)
        setTimeout(() => setDone(false), 1000)
      }}
    >
      <Icon name={done ? 'check' : 'copy'} size={13} />
    </button>
  )
}
