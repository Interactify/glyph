// Derive the ssh target host from a shell tool's raw args, so the UI can show "🌐 host" on a
// remote action. Mirrors browserAction(): parses the already-persisted command, so the badge
// survives a reload. Returns null when the command isn't a real ssh invocation.
const VALUE_FLAGS = new Set([
  '-p', '-i', '-o', '-l', '-F', '-J', '-b', '-c', '-D', '-e', '-L', '-R', '-W',
])

export function sshHost(argsJson?: string): string | null {
  if (!argsJson) return null
  let command: unknown
  try {
    command = JSON.parse(argsJson)?.command
  } catch {
    return null
  }
  if (typeof command !== 'string') return null
  // ssh must START a command segment (line start, or after |&;( or newline) — not mid-command
  // (e.g. `rsync -e ssh`) and not inside a quote (`echo "ssh x"`).
  const m = command.match(/(?:^|[|&;(\n])\s*ssh\s+(.+)/)
  if (!m) return null
  const tokens = m[1].trim().split(/\s+/)
  let i = 0
  while (i < tokens.length && tokens[i].startsWith('-')) {
    const flag = tokens[i]
    i += 1
    if (VALUE_FLAGS.has(flag)) i += 1 // this flag consumes the next token as its value
  }
  return tokens[i] || null
}
