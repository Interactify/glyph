import type { DbMessage } from '../lib/api'
import type { Message } from './sessionState'

/**
 * Which database row a conversation bubble came from.
 *
 * There is no id on the bubble to match — the store assigns its own — so the two lists are lined up
 * by position among user/assistant rows. That holds only while both lists contain the SAME rows,
 * and a sub-agent's final message breaks it: `sub_emit` forwards it through the parent's emit, so
 * it is persisted on the parent session and /messages returns it, while the conversation
 * deliberately does not show it. Counting it shifts every later bubble onto an earlier row — and
 * what Edit and Regenerate do with the answer is TRUNCATE from it, deleting real history.
 *
 * A row this conversation never showed is therefore never counted. Servers that do not send
 * delegation_id are unaffected: undefined is not a delegation.
 */
export function dbRowFor(rows: DbMessage[], conversation: Message[], messageId: string): string | undefined {
  const dbUA = rows.filter((r) => (r.role === 'user' || r.role === 'assistant') && !r.delegation_id)
  const convUA = conversation.filter((m) => m.role === 'user' || m.role === 'assistant')
  const i = convUA.findIndex((m) => m.id === messageId)
  return i >= 0 ? dbUA[i]?.id : undefined
}
