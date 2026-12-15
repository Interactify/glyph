import { useEffect, useRef, type RefObject } from 'react'

/**
 * Give the keyboard back to the control that opened a popover when it closes (final review M13).
 * The popovers take focus when they open; closing unmounts what held it, and focus fell to <body>,
 * so a person who opened one from ⌘K had to Tab from the top of the page. Only when focus really was
 * lost: a click-away ONTO another control has put focus there on purpose, and it stays.
 */
export function useReturnFocus(open: boolean, trigger: RefObject<HTMLElement | null>): void {
  const was = useRef(open)
  useEffect(() => {
    if (was.current && !open) {
      const at = document.activeElement
      if (!at || at === document.body) trigger.current?.focus()
    }
    was.current = open
  }, [open, trigger])
}
