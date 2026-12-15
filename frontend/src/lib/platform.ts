// Which platform the page runs on, for the labels that name a key. The command palette's handler
// accepts ⌘ and Ctrl alike (CommandPalette.tsx); what differs is only what a label should SAY, and
// a Windows or Linux user shown "⌘K" is shown a key they do not have.

/** A Mac (or an iPad/iPhone with a keyboard): userAgentData where the browser has it, else the
 *  older navigator.platform. */
export function isMac(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = (navigator as Navigator & { userAgentData?: { platform?: string } }).userAgentData
  const platform = ua?.platform || navigator.platform || ''
  return /mac|iphone|ipad|ipod/i.test(platform)
}

/** The command palette's chord as a label: "⌘K" on a Mac, "Ctrl K" everywhere else. */
export function paletteChord(): string {
  return isMac() ? '⌘K' : 'Ctrl K'
}

/** The activity rail's chord as a label: "⌘." on a Mac, "Ctrl ." everywhere else. */
export function railChord(): string {
  return isMac() ? '⌘.' : 'Ctrl .'
}
