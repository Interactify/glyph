import { useEffect, useState } from 'react'
import { api, type MediaStatusInfo } from '../lib/api'

type Kind = 'video' | 'image'

const COPY: Record<Kind, { a: string; name: string; off: string; render: string; takes: string }> = {
  video: { a: 'a video model', name: 'Video generation', off: 'Video generation is off.',
           render: 'While a video renders', takes: 'a 5 s clip takes about a minute' },
  image: { a: 'an image model', name: 'Image generation', off: 'Image generation is off.',
           render: 'While an image renders', takes: 'an image takes about half a minute' },
}

/** What the image or video tool would use right now, read from the servers' own model lists —
 *  nothing here to configure. */
export function MediaStatus({ kind, draft, saved }: { kind: Kind; draft?: boolean; saved?: boolean }) {
  const [status, setStatus] = useState<MediaStatusInfo | null>(null)
  const [failed, setFailed] = useState(false)
  const c = COPY[kind]
  useEffect(() => {
    let live = true
    const load = kind === 'image' ? api.imagesStatus : api.videoStatus
    load().then((s) => { if (live) { setStatus(s); setFailed(false) } },
                () => { if (live) setFailed(true) })
    return () => { live = false }
    // A completed save changes what the server enables, so ask again; the status is never read off
    // the checkbox, only off the server.
  }, [saved, kind])

  // The status is the SAVED state; a ticked box that is not saved yet must not be contradicted by it.
  if (status && draft !== undefined && draft !== status.enabled) {
    return <div className="text-sm" role="status">Saves with Save — then Glyph looks for {c.a}.</div>
  }
  if (failed) return <div className="text-xs text-[var(--danger)]">Could not reach Glyph to check for {c.a}</div>
  if (!status) return <div className="text-sm" role="status">Checking for {c.a}…</div>
  const old = status.leftover ? <Leftover path={status.leftover.path} bytes={status.leftover.bytes} /> : null
  if (!status.enabled) {
    return <div className="space-y-1"><div className="text-sm" role="status">{c.off}</div>{old}</div>
  }
  if (status.server && status.model) {
    return (
      <div className="space-y-1">
        <div className="text-sm" role="status">{status.model} on {status.server.name}</div>
        {status.exclusive && (
          <p className="text-[10px] text-[var(--faint)]">
            {c.render}, {waitingText(status.waiting_models)} on the same server{' '}
            {status.waiting_models?.length === 1 ? 'waits' : 'wait'} ({c.takes}).
          </p>
        )}
        {old}
      </div>
    )
  }
  if (status.unreachable?.length) {
    return (
      <div className="text-sm text-[var(--warn)]" role="status">
        Could not reach {status.unreachable.join(', ')} to ask which models it serves. Check its address under Model servers.
      </div>
    )
  }
  return (
    <div className="space-y-1">
      <div className="text-sm" role="status">None of your model servers offers {c.a}.</div>
      <p className="text-[10px] text-[var(--faint)]">
        Point a model server at a router that serves {c.a}, e.g. http://&lt;router&gt;:8080/v1
      </p>
      {old}
    </div>
  )
}

/** The router names the chat models that cannot run beside its media model; a model that can is not
 *  in the list, so naming them keeps the line from promising a wait the fast model never has. */
function waitingText(models: string[] | undefined): string {
  return models?.length ? models.join(', ') : 'chat models'
}

/** The local image model Glyph ran before images came from the server: still on disk, never deleted
 *  by Glyph itself — the person decides. */
function Leftover({ path, bytes }: { path: string; bytes: number }) {
  return (
    <p className="text-[10px] text-[var(--faint)]">
      The old local image model is still on disk: {path} ({(bytes / 1e9).toFixed(1)} GB). Glyph no longer
      uses it — delete the folder to free the space.
    </p>
  )
}
