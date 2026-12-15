// The two decisions public/sw.js makes. The worker is plain JS served as-is (no build step), so
// these bodies are copied into it; swLogic.test.ts fails if the two copies drift apart.
// Keep them dependency-free, with double quotes and no type-only syntax inside the bodies.

/** A payload URL from another origin must not steer the click: fall back to this app's root. */
export function targetUrl(payloadUrl: string, origin: string): string {
  try {
    const u = new URL(payloadUrl, origin)
    return u.origin === origin ? u.href : origin + "/"
  } catch (e) {
    return origin + "/"
  }
}
