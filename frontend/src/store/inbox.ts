import { create } from 'zustand'
import { api, type AppNotification } from '../lib/api'

type InboxState = {
  items: AppNotification[]
  unread: number
  load: () => Promise<void>
  addLive: (n: AppNotification) => void
  markRead: (id: string) => Promise<void>
  markAllRead: () => Promise<void>
  remove: (id: string) => Promise<void>
}

export const useInbox = create<InboxState>((set, get) => ({
  items: [],
  unread: 0,
  load: async () => { const r = await api.getNotifications(); set({ items: r.items, unread: r.unread }) },
  addLive: (n) => set((s) => ({ items: [n, ...s.items], unread: s.unread + 1 })),
  markRead: async (id) => {
    await api.readNotification(id)
    set((s) => ({ items: s.items.map((i) => (i.id === id ? { ...i, read: 1 } : i)),
                  unread: Math.max(0, s.unread - 1) }))
  },
  markAllRead: async () => { await api.readAllNotifications(); set((s) => ({ items: s.items.map((i) => ({ ...i, read: 1 })), unread: 0 })) },
  remove: async (id) => { await api.deleteNotification(id); set((s) => ({ items: s.items.filter((i) => i.id !== id) })) },
}))
