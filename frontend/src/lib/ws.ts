import type { ServerEvent, UserMessage } from './events'
import { wsUrl } from './origin'

const WS_URL = wsUrl(import.meta.env.VITE_WS_URL)

export type Connection = {
  send: (text: string) => void
  close: () => void
}

// Connect to the backend, dispatching every server event to onEvent.
// Reconnects with a fixed backoff until closed. onStatus reports live connectivity
// so the UI can tell the user when the backend is down (instead of looking idle).
export function connect(
  onEvent: (e: ServerEvent) => void,
  onStatus?: (connected: boolean) => void,
): Connection {
  let socket: WebSocket | null = null
  let closed = false

  const open = () => {
    socket = new WebSocket(WS_URL)
    socket.onopen = () => onStatus?.(true)
    socket.onmessage = (msg) => {
      try {
        onEvent(JSON.parse(msg.data) as ServerEvent)
      } catch {
        /* ignore malformed frames */
      }
    }
    socket.onclose = () => {
      onStatus?.(false)
      if (!closed) setTimeout(open, 1000)
    }
  }
  open()

  return {
    send: (text: string) => {
      const payload: UserMessage = { type: 'user_message', text }
      socket?.send(JSON.stringify(payload))
    },
    close: () => {
      closed = true
      socket?.close()
    },
  }
}
