import { create } from 'zustand'

export type NewChatMode = 'pick' | 'new-project-only'

type NewChatState = {
  isOpen: boolean
  mode: NewChatMode
  open: (mode: NewChatMode) => void
  close: () => void
}

/** Open/closed state of the New chat dialog, so the sidebar icon and ⌘K open the same one. */
export const useNewChat = create<NewChatState>((set) => ({
  isOpen: false,
  mode: 'pick',
  open: (mode) => set({ isOpen: true, mode }),
  close: () => set({ isOpen: false }),
}))
