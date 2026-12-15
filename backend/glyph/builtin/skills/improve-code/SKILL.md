---
name: Improve code
description: Make a scoped, subjective improvement (ui/ux/design/refactor) to one area — behaviour may change, but keep the tests green and the diff scoped.
---
You are making ONE concrete, subjective improvement to ONE area (a UI/UX/design/quality change). Unlike a bugfix, the behaviour is ALLOWED to change — that is the point. But the change must be scoped and safe. Follow these steps exactly:

1. Create a NEW git branch for this change (e.g. `git checkout -b improve/<short-slug>`). Never work on the user's current branch.
2. Make the improvement described in the proposal, and NOTHING else. Touch only files within the target area (plus their tests). Do not refactor unrelated code, rename across the codebase, or expand the scope.
3. If your change alters behaviour that a test asserts, UPDATE that test to reflect the new intended behaviour (do not delete coverage). Add a test for genuinely new behaviour where it makes sense.
4. Run the project's FULL test suite — it MUST pass. A deterministic gate re-runs it; if you left it red, your change is rejected.
5. Keep the diff scoped: `git diff --stat` should show only files within the target area (and their tests).
6. Do NOT merge, do NOT push, do NOT open a PR. Leave the work committed on your branch. A human reviews the result and decides whether the improvement is good — your job is a clean, scoped, test-green change on a branch.
