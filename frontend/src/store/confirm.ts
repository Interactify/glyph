import { create } from 'zustand'

export type ConfirmOpts = {
  title: string
  body?: string
  confirmLabel?: string
  cancelLabel?: string
  danger?: boolean
  // An optional extra decision taken WITH the confirmation (e.g. "also erase what Glyph learned"),
  // so a destructive choice is made explicitly in one dialog instead of a second prompt.
  checkbox?: { label: string; defaultChecked?: boolean }
}

export type ConfirmResult = { ok: boolean; checked: boolean }

type ConfirmState = {
  open: boolean
  opts: ConfirmOpts | null
  checked: boolean
  resolve: ((r: ConfirmResult) => void) | null
  confirm: (opts: ConfirmOpts) => Promise<ConfirmResult>
  setChecked: (v: boolean) => void
  respond: (ok: boolean) => void
}

// Promise-based in-app confirmation, replacing native window.confirm (which clashes with the
// app's look). Call confirmAction(...) for a yes/no, or confirmChoice(...) when the dialog also
// carries a checkbox decision.
export const useConfirm = create<ConfirmState>((set, get) => ({
  open: false,
  opts: null,
  checked: false,
  resolve: null,
  confirm: (opts) =>
    new Promise<ConfirmResult>((resolve) => {
      // A second confirmation arriving while one is still pending used to overwrite `resolve` in
      // the store outright — the FIRST promise's resolver reference was lost, so whatever called
      // `await confirmAction(...)` for it hung forever: no error, no log, the handler abandoned
      // mid-flight. The overlay blocks pointer-driven overlap today (only one dialog can be open),
      // so this is latent rather than routinely hit, but a caller should never be able to leave
      // another one dangling. Settle the displaced one as declined — the same outcome every
      // existing caller already handles (`if (!(await confirmAction(...))) return`) — rather than
      // reject and risk an unhandled rejection somewhere nothing expects `confirmAction` to throw.
      const displaced = get().resolve
      if (displaced) displaced({ ok: false, checked: false })
      set({ open: true, opts, resolve, checked: !!opts.checkbox?.defaultChecked })
    }),
  setChecked: (v) => set({ checked: v }),
  respond: (ok) => {
    get().resolve?.({ ok, checked: ok && get().checked })
    set({ open: false, opts: null, resolve: null, checked: false })
  },
}))

/** Yes/no confirmation. */
export const confirmAction = (opts: ConfirmOpts) =>
  useConfirm.getState().confirm(opts).then((r) => r.ok)

/** Confirmation that also carries a checkbox decision. */
export const confirmChoice = (opts: ConfirmOpts) => useConfirm.getState().confirm(opts)
