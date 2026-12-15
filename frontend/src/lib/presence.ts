// Tells the server which session this tab is looking at, so it sends no push for it. The server
// forgets after 60 s, hence the 20 s beat while looking; hidden, blurred or closed clears it at once.
// "Looking" is a focused window, not just a visible one: a desktop window left showing the session
// stays "visible" while the person is away, and that silenced every push for it.
const BEAT_MS = 20_000
const looking = () => document.visibilityState === 'visible' && document.hasFocus()

type Post = (sid: string, visible: boolean, opts?: { keepalive?: boolean }) => Promise<void>

export function start(
  getSelected: () => string | null,
  post: Post,
  // Lets the caller say "the selection moved" so the swap is reported now, not on the next beat.
  onSelect?: (cb: () => void) => () => void,
): () => void {
  let last: string | null = null
  const report = (sid: string, visible: boolean) => {
    // A locked phone cancels a plain fetch; the hidden report is the one that must arrive.
    post(sid, visible, visible ? undefined : { keepalive: true }).catch(() => {})
  }
  const beat = () => {
    const sid = getSelected()
    if (last && last !== sid) report(last, false)
    last = null
    if (!looking() || !sid) return
    last = sid
    report(sid, true)
  }
  const hide = () => {
    const sid = last ?? getSelected()
    last = null
    if (sid) report(sid, false)
  }
  const onVisibility = () => (looking() ? beat() : hide())
  document.addEventListener('visibilitychange', onVisibility)
  window.addEventListener('focus', onVisibility)
  window.addEventListener('blur', onVisibility)
  window.addEventListener('pagehide', hide)
  const timer = setInterval(beat, BEAT_MS)
  const unsub = onSelect?.(() => { if (getSelected() !== last) beat() })
  beat()
  return () => {
    clearInterval(timer)
    unsub?.()
    document.removeEventListener('visibilitychange', onVisibility)
    window.removeEventListener('focus', onVisibility)
    window.removeEventListener('blur', onVisibility)
    window.removeEventListener('pagehide', hide)
  }
}
