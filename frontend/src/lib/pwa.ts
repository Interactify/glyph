export async function register(): Promise<ServiceWorkerRegistration | null> {
  // A worker (and push) needs https or localhost; a plain-http LAN address has neither.
  if (!window.isSecureContext || !('serviceWorker' in navigator)) return null
  try {
    return await navigator.serviceWorker.register('/sw.js', { scope: '/' })
  } catch {
    return null
  }
}

function keyBytes(b64url: string): Uint8Array<ArrayBuffer> {
  const pad = '='.repeat((4 - (b64url.length % 4)) % 4)
  const raw = atob((b64url + pad).replace(/-/g, '+').replace(/_/g, '/'))
  const out = new Uint8Array(new ArrayBuffer(raw.length))
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i)
  return out
}

function sameKey(a: ArrayBuffer | null | undefined, b: Uint8Array): boolean {
  if (!a) return false
  const x = new Uint8Array(a)
  return x.length === b.length && x.every((v, i) => v === b[i])
}

/** Why a subscribe could not even start, so the UI can say it in words instead of showing a TypeError. */
export class PushUnavailableError extends Error {
  constructor() { super('Push is not available in this browser'); this.name = 'PushUnavailableError' }
}
export class PushBlockedError extends Error {
  constructor() { super('Notifications are blocked for this site in the browser settings'); this.name = 'PushBlockedError' }
}

export async function subscribeThisDevice(publicKey: string): Promise<PushSubscriptionJSON> {
  // Checked before the prompt: asking permission for something this browser cannot deliver (an iOS tab
  // outside the home screen has no PushManager) would burn the one prompt for nothing.
  if (typeof Notification === 'undefined' || !('serviceWorker' in navigator) || !('PushManager' in window)) {
    throw new PushUnavailableError()
  }
  // First, before any await: iOS only honours the permission prompt inside the tap's user activation.
  const perm = await Notification.requestPermission()
  if (perm !== 'granted') throw new PushBlockedError()
  const reg = await register()
  if (!reg || !('PushManager' in window)) throw new Error('Push is not available here (needs https and a supporting browser).')
  const ready = await navigator.serviceWorker.ready
  const key = keyBytes(publicKey)
  let sub = await ready.pushManager.getSubscription()
  // A subscription made under another server key (a reset database) can never be pushed to.
  if (sub && !sameKey(sub.options?.applicationServerKey, key)) {
    await sub.unsubscribe()
    sub = null
  }
  sub ??= await ready.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key })
  return sub.toJSON()
}

/** iOS only delivers web push to an installed home-screen app, so a plain Safari tab must say so. */
export function isIosNotStandalone(nav: Navigator & { standalone?: boolean }, win: Window): boolean {
  const ios = /iPhone|iPad|iPod/.test(nav.userAgent)
  const standalone = nav.standalone === true || !!win.matchMedia?.('(display-mode: standalone)').matches
  return ios && !standalone
}
