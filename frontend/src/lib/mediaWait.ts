/** The line for a chat call Glyph holds while a render runs on its model's server: the router swaps
 *  the chat model out for an image or a video model, so the call waits in Glyph's own queue. */
export function renderingText(kind: string | undefined, server: string): string {
  if (kind === 'image') return `waiting — an image is rendering on ${server}`
  if (kind === 'video') return `waiting — a video is rendering on ${server}`
  return `waiting — a render is running on ${server}`
}
