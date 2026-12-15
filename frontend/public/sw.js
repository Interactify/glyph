// Push only. No fetch handler and no cache: index.html must stay no-cache (a cached shell
// served a stale bundle after every deploy), and a worker that caches would undo that.
self.addEventListener("install", () => self.skipWaiting())
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()))
// Every push shows a notification. A push that shows nothing is a "silent push", and Safari/iOS
// revokes the subscription after a few (userVisibleOnly); Chrome shows a generic notice instead.
// Not wanting a push for a session being watched is the server's job (the presence gate).
self.addEventListener("push", (e) => {
  const p = (() => { try { return e.data.json() } catch (err) { return null } })()
  const n = p || { title: "Glyph", body: "Something needs a look", url: "/" }
  e.waitUntil(self.registration.showNotification(n.title || "Glyph", { body: n.body, tag: n.tag, renotify: !!n.tag,
    data: { url: targetUrl(n.url || "/", self.location.origin) }, icon: "/icons/icon-192.png" }))
})
self.addEventListener("notificationclick", (e) => {
  e.notification.close()
  const url = (e.notification.data && e.notification.data.url) || "/"
  e.waitUntil((async () => {
    const list = await self.clients.matchAll({ type: "window", includeUncontrolled: true })
    const c = list.find((x) => x.url.startsWith(self.location.origin)) || list[0]
    if (c) {
      // focus first (it needs the tap's user activation); navigate rejects for an uncontrolled client.
      try { await c.focus(); await c.navigate(url); return } catch (err) { /* fall through to a new window */ }
    }
    await self.clients.openWindow(url)
  })())
})

/* targetUrl: identical to frontend/src/lib/swLogic.ts (a test compares them) */
function targetUrl(payloadUrl, origin) {
  try {
    const u = new URL(payloadUrl, origin)
    return u.origin === origin ? u.href : origin + "/"
  } catch (e) {
    return origin + "/"
  }
}
