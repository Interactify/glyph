// Mirrors backend/glyph/agent/events.py — the backend/frontend event contract.
import type { QueueItem, ProcRecord, LlmCall, ServerSpeed, AutopilotLogLine } from './api'

/** What the hub stamps on every session event (backend glyph/live.py): this process, and how far
 *  the session's events have got. A tail entry that folded several tokens carries the first one's. */
export type Stamp = { seq?: number; epoch?: string; seq_first?: number }

/** One row of a turn's bill (backend agent/manifest.py). */
export type BillRow = { name: string; tokens: number }

/** A second opinion's outcome, as the backend recorded it (second_opinion.review_outcome): the
 *  reviewer's own last-line verdict — '' when it gave none or its pass rested on a citation that did
 *  not check out — its label ("same model, fresh context" or "model X"), the review in plain words,
 *  and the warning about its own citations ('' when they all checked out). */
export type SecondOpinionReview = { verdict: string; label: string; review: string; warning: string
  /** answer_digest of the answer it checked (lib/secondOpinion `answerDigest`) */
  answer?: string }

export type ServerEvent =
  | { type: 'run_started'; task: string; model?: string; delegation_id?: string }
  | { type: 'assistant_token'; delta: string; delegation_id?: string | null }
  | { type: 'reasoning_token'; delta: string; delegation_id?: string | null }
  | { type: 'assistant_message_complete'; content: string; reasoning?: string; internal?: boolean
      delegation_id?: string | null }
  | { type: 'tool_call_delta'; index: number; id: string; tool: string; args_delta: string; reset?: boolean; delegation_id?: string | null }
  | { type: 'tool_call_start'; id: string; tool: string; args_raw: string; delegation_id?: string | null }
  | { type: 'tool_call_progress'; id: string; tool: string; text: string; delegation_id?: string | null; session_id?: string
      /** The call has not begun: it waits for writers or a slot (a background delegate). */
      waiting?: boolean }
  | {
      type: 'tool_call_result'
      id: string
      tool: string
      ok: boolean
      summary: string
      result: Record<string, unknown>
      ms?: number
      delegation_id?: string | null
      /** The step took a screenshot, saved under this tool call's id. */
      has_screenshot?: boolean
      /** The step rendered a video, served from the session under this tool call's id. */
      has_video?: boolean
    }
  | { type: 'knowledge_used'; skills: string[]; memory: number }
  | { type: 'knowledge_learned'; skills: string[]; memory: string[] }
  | { type: 'run_finished'; delegation_id?: string }
  // a question put to the person is no longer wanted: whoever asked it has gone
  | { type: 'prompt_withdrawn'; id: string; delegation_id?: string | null; session_id?: string }
  | { type: 'notice'; message: string; delegation_id?: string | null }
  // a catalogued behaviour (backend agent/behaviours.py) acted: `tokens` is what it added to the prompt
  | { type: 'behaviour_spoke'; name: string; tokens: number; delegation_id?: string | null }
  // programs a run started that still run after it ended (backend glyph/leftovers.py): a card that
  // asks the person whether to stop them; `id` is the message the answer is recorded on
  | { type: 'left_running'; id: string; run: string; processes: LeftProcess[]; session_id?: string }
  | { type: 'left_running_update'; id: string; state: LeftState; result?: LeftResult; session_id?: string }
  | { type: 'lead_note'; comment: string; outcome?: string; task?: string; halt?: boolean; delegation_id?: string | null }
  | { type: 'run_error'; message: string; delegation_id?: string | null }
  | { type: 'session_status'; session_id: string; status: string; error?: string }
  // how many prompts wait on the person in a session, sent whenever that number changes (C4)
  | { type: 'session_needs_you'; session_id: string; project_id: string; count: number }
  | { type: 'queue_state'; paused: boolean; items: QueueItem[] }
  | { type: 'llm_queue'; calls: LlmCall[]; speed?: Record<string, ServerSpeed> }
  | { type: 'context_usage'; used: number; limit: number; label?: string; session_id?: string
      /** the share of the window the gates measure against (0/absent: none); `limit` stays the window */
      budget?: number
      window?: number
      /** this run's largest measured prompt */
      peak?: number
      /** a reading taken after the run: what the next run starts with, not a live size */
      resting?: boolean
      /** whose window: set on a sub-agent's reading, absent/null on the main run's */
      delegation_id?: string | null
      /** What the prompt is made of: one row per named contributor, one `tools:<name>` row per
       *  exposed schema, then `history`. Uncalibrated chars/4 — the rows do NOT sum to `used`. */
      bill?: BillRow[] }
  | { type: 'open_chat_added'; chat: import('./api').OpenChat }
  | { type: 'open_chat_removed'; session_id: string }
  | { type: 'session_renamed'; session_id: string; title: string }
  | { type: 'context_compressed'; session_id: string }
  | { type: 'approval_requested'; id: string; command: string; session_id?: string }
  /** Computer use: the first time a run wants to operate an app, the person is asked (a real prompt,
   *  resolved through /api/approvals/{id}). `question` is shown verbatim. */
  | { type: 'app_access_requested'; id: string; app: string; bundle_id: string; question: string; session_id?: string }
  /** Which app this conversation operates right now ('' = none). Live only: never persisted. */
  | { type: 'computer_status'; app: string; session_id?: string }
  | { type: 'clarify_requested'; id: string; question: string; options?: string[]; multi?: boolean; session_id?: string; area?: string; intro?: string; can_skip?: boolean; questions?: { question: string; options: string[]; recommended: string; multi?: boolean }[] }
  | { type: 'password_requested'; id: string; prompt: string; session_id?: string }
  | { type: 'verification_report'; ok: boolean; report: string; incomplete?: boolean; images?: unknown[]; session_id?: string }
  | { type: 'verify_escalation'; id: string; feedback: string; incomplete?: boolean; session_id?: string }
  | { type: 'change_summary'; files: { path: string; status: string }[]; diff: string; truncated: boolean; can_undo: boolean; session_id?: string }
  | { type: 'screenshot'; b64: string; caption: string; session_id?: string }
  | { type: 'token_usage'; prompt: number; completion: number; session_id?: string
      /** whose call: set on a sub-agent's, absent/null on the main run's */
      delegation_id?: string | null }
  | { type: 'global_saved'; tokens_in: number; tokens_out: number }
  | { type: 'notification'; id: string; kind: string; title: string; body: string; session_id?: string; project_id?: string }
  | { type: 'process'; event: string; process: ProcRecord }
  | { type: 'delegation_started'; id: string; employee: string; role: string; task: string; parent_delegation_id: string | null; session_id?: string
      /** the plan task this sub-agent works on, or '' for one the conversation delegated */
      node_id?: string
      /** the playbook it runs under (research, review, …) */
      playbook?: string
      /** the branch a writer of a concurrent turn works on, in its own worktree; null otherwise */
      branch?: string | null
      /** a second opinion: the digest of the exact answer it checks (lib/secondOpinion) */
      answer_digest?: string
      /** the `delegate` call that started it; '' for one nothing called (a plan task, a verifier) */
      call_id?: string }
  | { type: 'delegation_complete'; id: string; ok: boolean; result: string; session_id?: string
      // done | error | stopped. `ok` is a two-way answer to a three-way question: a run you
      // stopped, or one that hit its context budget, neither finished nor failed.
      status?: 'done' | 'error' | 'stopped'
      /** a second opinion's outcome (backend second_opinion.review_outcome); absent for any other */
      review?: SecondOpinionReview | null }
  // a plan task's sub-agent that finished on its own branch and waits its turn to land (parallel C3)
  | { type: 'delegation_landing'; id: string; result?: string; session_id?: string }
  | { type: 'blueprint_updated'; session_id?: string }
  | { type: 'plan_updated'; session_id: string; plan: import('./api').LivingPlan | null }
  | { type: 'session_flags'; session_id: string; plan_mode?: boolean }
  | { type: 'scope_updated'; session_id?: string }
  | { type: 'spec_updated'; session_id?: string }
  | { type: 'blocked_task'; id: string; task_id: string; title?: string; feedback?: string; session_id?: string }
  // a task that got there in a later round: its card is withdrawn
  | { type: 'blocked_task_resolved'; id: string; task_id: string; session_id?: string }
  // a writing sub-agent's branch that did not land: it conflicts with earlier work in `files`
  | { type: 'branch_conflict'; id: string; delegation_id: string; task?: string; branch: string; files: string[]; session_id?: string
      /** conflict | untracked | symlink | dirty | busy | detached | inprogress | moved | switched | merge |
       *  submodule | hidden | git | interrupted | unfinished */
      kind?: string
      /** why it did not land, worded for the person: "it conflicts with earlier work in a.txt" */
      reason?: string
      /** the checkout's branch it was to land on; a retry lands there or not at all */
      onto?: string
      /** a landing cut short: the exact commands to settle it by hand, never run by Glyph ("#" lines explain) */
      commands?: string[] }
  // its card was answered (kept, landed, discarded); `note` says what became of the branch
  | { type: 'branch_conflict_resolved'; id: string; note?: string; session_id?: string }
  // `running`: the titles of the OTHER plan tasks running at the same time (a wave, parallel C3)
  | { type: 'activity_phase'; phase: string; title: string; model: string; node_id: string; running?: string[]; session_id?: string }
  | { type: 'loop_progress'; count: number; limit: number; session_id?: string }
  | { type: 'diagnose_progress'; project_id: string; line: AutopilotLogLine; live: boolean }
  | { type: 'integrations_updated'; project_id: string }
  // the project's gap list changed (a row recorded, counted again or resolved)
  | { type: 'gaps_updated'; project_id: string }

export type UserMessage = { type: 'user_message'; text: string }

export type LeftProcess = { pid: number; name: string }
export type LeftState = 'open' | 'stopped' | 'kept'
export type LeftResult = { stopped: number[]; gone: number[]; kept: number[]; failed: number[] }
