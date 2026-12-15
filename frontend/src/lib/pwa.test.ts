import { describe, it, expect, vi, afterEach } from 'vitest'
import { PushUnavailableError, isIosNotStandalone, register, subscribeThisDevice } from './pwa'

const IPHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15'
const win = { matchMedia: () => ({ matches: false }) } as unknown as Window

describe('isIosNotStandalone', () => {
  it('is true for an iPhone tab', () => {
    expect(isIosNotStandalone({ userAgent: IPHONE, standalone: false } as any, win)).toBe(true)
  })
  it('is false when installed', () => {
    expect(isIosNotStandalone({ userAgent: IPHONE, standalone: true } as any, win)).toBe(false)
  })
  it('is false on Android', () => {
    expect(isIosNotStandalone({ userAgent: 'Mozilla/5.0 (Linux; Android 14)' } as any, win)).toBe(false)
  })
})

describe('register', () => {
  afterEach(() => vi.unstubAllGlobals())
  it('returns null outside a secure context', async () => {
    vi.stubGlobal('isSecureContext', false)
    expect(await register()).toBeNull()
  })
  it('returns null without serviceWorker', async () => {
    vi.stubGlobal('isSecureContext', true)
    expect('serviceWorker' in navigator).toBe(false)
    expect(await register()).toBeNull()
  })
})

describe('subscribeThisDevice', () => {
  afterEach(() => vi.unstubAllGlobals())
  const setup = (existing: unknown) => {
    const order: string[] = []
    const sub = { toJSON: () => ({ endpoint: 'e' }) }
    const pm = {
      getSubscription: vi.fn(async () => existing),
      subscribe: vi.fn(async () => { order.push('subscribe'); return sub }),
    }
    vi.stubGlobal('isSecureContext', true)
    vi.stubGlobal('PushManager', class {})
    vi.stubGlobal('Notification', { requestPermission: vi.fn(async () => { order.push('perm'); return 'granted' }) })
    Object.defineProperty(navigator, 'serviceWorker', {
      configurable: true,
      value: { register: vi.fn(async () => { order.push('register'); return {} }), ready: Promise.resolve({ pushManager: pm }) },
    })
    return { order, pm }
  }
  afterEach(() => { delete (navigator as any).serviceWorker })

  it('asks for permission before registering', async () => {
    const { order } = setup(null)
    await subscribeThisDevice('AQID')
    expect(order.slice(0, 2)).toEqual(['perm', 'register'])
  })
  it('resubscribes when the existing subscription has another server key', async () => {
    const unsubscribe = vi.fn(async () => true)
    const { pm } = setup({ options: { applicationServerKey: new Uint8Array([9, 9, 9]).buffer }, unsubscribe })
    await subscribeThisDevice('AQID')
    expect(unsubscribe).toHaveBeenCalled()
    expect(pm.subscribe).toHaveBeenCalled()
  })
  it('keeps an existing subscription with the same key', async () => {
    const unsubscribe = vi.fn()
    const { pm } = setup({ options: { applicationServerKey: new Uint8Array([1, 2, 3]).buffer }, unsubscribe, toJSON: () => ({ endpoint: 'old' }) })
    expect(await subscribeThisDevice('AQID')).toEqual({ endpoint: 'old' })
    expect(unsubscribe).not.toHaveBeenCalled()
    expect(pm.subscribe).not.toHaveBeenCalled()
  })
  it('throws a typed error and never prompts when push is unsupported', async () => {
    const requestPermission = vi.fn()
    vi.stubGlobal('Notification', { requestPermission })
    vi.stubGlobal('PushManager', undefined)
    delete (window as any).PushManager
    await expect(subscribeThisDevice('AQID')).rejects.toBeInstanceOf(PushUnavailableError)
    expect(requestPermission).not.toHaveBeenCalled()
  })
})
