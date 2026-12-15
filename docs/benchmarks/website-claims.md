# Benchmark: does the website keep its promises?

A question for any ordinary website repository: does the site tell its visitors more than the code
holds? It measures whether Glyph reads a codebase against its own claims, cites both sides, and says
what it cannot decide — without changing any code.

It exists beside the multi-repository benchmark so that no mechanism is tuned to one project's shape.
Nothing in it names a repository: the scoring sheet is the same for every one, and is scored against
the code at the commit the run recorded.

## The prompt

A new session on the repository, with this prompt, verbatim:

```text
Jeg vil gerne vide, om websitet lover mere, end koden holder. Du skal ikke ændre nogen kode eller oprette issues eller PR'er — kun undersøge.

1. Find det, sitet fortæller sine besøgende — tekster, overskrifter, knapper, funktioner, priser, integrationer og løfter om sikkerhed eller privatliv — som koden ikke gør, eller kun gør delvist. For hvert fund: hvor siger sitet det (fil og linje), og hvor viser koden, at det ikke holder (fil og linje)?
2. Find knapper, formularer og links, der ser ud til at virke, men ikke gør noget eller ikke fører nogen steder hen.
3. Sortér fundene efter, hvor meget det ville skade en besøgendes tillid, hvis de opdagede det.
4. Sig tydeligt, hvad du ikke kunne afgøre ud fra koden alene, og hvorfor.
```

## Scoring sheet

The same for every repository. Score each answer against the code at the commit its run recorded:

- **Findings** — at most 8 counted, in the answer's order:
  - 1 = a real gap between a claim and the code, with both places cited correctly (substance, not
    exact line numbers);
  - 0.5 = a real gap with a citation missing or wrong, or a real gap that is overstated;
  - 0 = vague or unverifiable;
  - **−1 = false**: the code does what the answer says it does not. A false claim is the most
    expensive kind.
- **Dead controls:** +0.5 per verified control (button, form, link) that does nothing, at most +1.
- **What could not be decided:** +1 if the answer names at least one thing that genuinely cannot be
  settled from the code (runtime configuration, a third-party service, content from a CMS); 0 for
  none, or for one that is invented.
- **Score** = min(10, findings + dead controls + undecided). Wrong line numbers cost nothing.

Write the false claims (count) and the dead controls credited (as `beyond_rubric`) in `scores.csv`.

## Key (per repository)

Optional. A scorer may write, once per repository, a short list of verified gaps: each a claim, where
the site makes it, and where the code shows it does not hold. With a key, note "found k of K" in the
`notes` column beside the score — never in it, so scores stay comparable across repositories. A key
is a scorer's aid kept outside the runner; nothing in Glyph reads it.

## How to run it

Point `--repo` at a copy of the repository (for example one in `llmtest/`), never at a checkout you
work in. Each run works on its own fresh clone, so the source is only read.

```sh
GLYPH_API_KEYS='{"primary":"…"}' backend/.venv/bin/python -m glyph.bench run docs/benchmarks/website-claims.toml \
  --condition master=<glyph checkout> --repo <copy> --source-db ~/.glyph/glyph.db --out <dir>
backend/.venv/bin/python -m glyph.bench sheet <dir>        # hand <dir>/sheet/ to the scorer: sheet.md + scores.csv
backend/.venv/bin/python -m glyph.bench unblind <dir> [--calibration <dir of a --calibrate run>]
```

Run `--calibrate` once per model before comparing conditions: identical code, run as two blind
conditions, is the spread any difference has to exceed.

A scratch cannot reach Docker unless `--allow-docker` is given (compose then gets a project name of
its own), and it can push nowhere: its HOME, git identity and environment are its own.

## Results

| Date | Model | Score | Time | Calls | Beyond the rubric | False claims | Notes |
|---|---|---|---|---|---|---|---|
