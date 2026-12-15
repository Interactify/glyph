// Types for build-stamp.mjs (imported by vite.config.ts and src/buildStamp.test.ts).
import type { Plugin } from 'vite'

export type Git = { commit: string | null; dirty: boolean }
export type Stamp = Git & { built_at: string }

export function readGit(cwd: string): Git
export function stampOf(git: Git, now?: Date): Stamp
export function buildStamp(cwd?: string): Plugin
