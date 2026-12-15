import { MediaStatus } from './MediaStatus'

/** What the video tool would use right now (MediaStatus, kind video). */
export function VideoSettings({ draft, saved }: { draft?: boolean; saved?: boolean } = {}) {
  return <MediaStatus kind="video" draft={draft} saved={saved} />
}
