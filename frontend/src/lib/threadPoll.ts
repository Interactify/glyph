import { useDelegations } from '../store/delegations'

// Reading one sub-agent's thread while it is shown — ONE reader per sub-agent, however many views
// show it: the row in the conversation and the running-now strip's drawer can both be open on the
// same sub-agent, and each used to poll it every five seconds on its own.
//
// What a reader does (unchanged from SubagentRow's own poll): read at once, then every 5 s. Keeping
// up while it runs is the easy half. The hard half is that a sub-agent's thread is written when the
// RUN flushes — after verification, itself a model call of seconds to minutes — so asking once "the
// moment it stops running" always came back empty, and the report, whose only copy is in that
// thread, was never asked for again. Once it has stopped, the reader waits for the report itself
// (flush writes one INSERT at a time, so a read lands between a sub-agent's first step and its
// report) or gives up after about two minutes — a sub-agent that was stopped never writes one.
// The timer reads the store rather than holding the rows: holding them made every answer a new
// identity, which restarted the reader, which read again — an unbroken loop of requests.

const EVERY_MS = 5000
const GIVE_UP_AFTER = 24

type Reader = { views: number; timer: ReturnType<typeof setInterval> | null; start: () => void }
const readers = new Map<string, Reader>()

/** Keep this sub-agent's thread read while it is shown; call the returned function when it is not.
 *  `running` is whether it is still working — a change of it starts a fresh reader, as before. */
export function watchThread(id: string, running: boolean): () => void {
  const key = `${id}|${running ? 1 : 0}`
  let r = readers.get(key)
  if (r) {
    r.views += 1
    // A view opening on a reader that has given up asks again, as a view of its own always did.
    if (!r.timer) r.start()
  } else {
    const reader: Reader = { views: 1, timer: null, start: () => {} }
    reader.start = () => {
      const load = () => { void useDelegations.getState().open(id) }
      load()
      let tries = 0
      const timer = setInterval(() => {
        if (!running) {
          tries += 1
          const have = useDelegations.getState().openEvents[id]
          const hasReport = !!have && have.some((x) => (x as { kind?: string }).kind === 'message')
          if (hasReport || tries > GIVE_UP_AFTER) { clearInterval(timer); reader.timer = null; return }
        }
        load()
      }, EVERY_MS)
      reader.timer = timer
    }
    reader.start()
    r = reader
    readers.set(key, r)
  }
  const mine = r
  return () => {
    mine.views -= 1
    if (mine.views > 0) return
    if (mine.timer) clearInterval(mine.timer)
    readers.delete(key)
  }
}
