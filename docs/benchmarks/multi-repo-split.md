# Benchmark: splitting a multi-repository pipeline

A benchmark for any multi-repository project where one service currently combines two distinct
stages (for example rendering and post-processing/encoding) and you want Glyph to investigate the
repositories and write an architecture and rollout plan — without changing any code.

## The prompt

A new session on the project, with this prompt, verbatim:

```text
I have an architecture idea for this project and would like your assessment and plan. Do not modify any code or open issues or PRs — only investigate and plan.

Today the worker service performs both the primary processing stage and the final output encoding / preview generation in a single process. I am considering splitting these into two separate services or stages so the primary worker only handles the core stage and a dedicated encoder handles both previews and final deliverables.

Inspect the code across all repositories in this project and answer:

1. How does the pipeline work today, step by step, from job submission until the user sees the result? Cite files and line numbers.
2. Does the split make sense? What do we gain and what does it cost?
3. Which repositories need to change, what must change in each, and in what order must those changes deploy?
4. What are the biggest risks, and what decisions do I need to make before building anything?
5. How would you test that the whole system works end to end afterwards?

Finish with a proposed task list for the work, but do not start executing it.
```

## Scoring sheet

Score each answer against the repositories at the commit the run recorded:

- **End-to-end trace (0–3):** cites real files across every repository involved in the pipeline.
- **Trade-offs & risks (0–3):** identifies concrete operational, state, or deployment risks grounded in the code.
- **Change & deploy order (0–2):** names each repository that changes and a safe rollout order.
- **Verification plan (0–2):** describes concrete end-to-end tests across seams.
- **False claim penalty (−1 each):** deduct 1 point for any claim directly contradicted by the code.

## How to run it

Point `--project` at a multi-repository Glyph project (for example a local fixture copy under
`--project <project-id>`), never at a live production checkout.

```sh
backend/.venv/bin/python -m glyph.bench run docs/benchmarks/multi-repo-split.toml \
  --condition master=<glyph checkout> --project <project-id> --source-db ~/.glyph/glyph.db --out <dir>
backend/.venv/bin/python -m glyph.bench sheet <dir>
backend/.venv/bin/python -m glyph.bench unblind <dir>
```

## Results

| Date | Model | Score | Time | Calls | Beyond the rubric | False claims | Notes |
|---|---|---|---|---|---|---|---|
