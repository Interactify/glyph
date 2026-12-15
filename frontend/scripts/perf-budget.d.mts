// Types for the parts of perf-budget.mjs the unit suite imports (src/perf/perfBudget.test.ts).

export type ManifestChunk = {
  file: string
  src?: string
  name?: string
  isEntry?: boolean
  isDynamicEntry?: boolean
  imports?: string[]
  dynamicImports?: string[]
  css?: string[]
}
export type Manifest = Record<string, ManifestChunk>

export type MeasuredFile = { file: string; bytes: number; gzip: number }
export type Row = { file: string; type: 'js' | 'css'; kind: 'initial' | 'lazy'; bytes: number; gzip: number }
export type Budgets = { initialJsGzip: number; lazyJsGzip: number }
export type Breach = { rule: 'initial' | 'lazy'; file: string | null; gzip: number; limit: number }
export type Result = { ok: boolean; initialJsGzip: number; breaches: Breach[] }

export const KB: number
export const BUDGETS: Budgets
export function initialFiles(manifest: Manifest): Set<string>
export function classify(manifest: Manifest, files: MeasuredFile[]): Row[]
export function evaluate(table: Pick<Row, 'file' | 'type' | 'kind' | 'gzip'>[], budgets?: Budgets): Result
export function format(table: Row[], result: Result, budgets?: Budgets): string
export function measure(frontendDir: string): Row[]
