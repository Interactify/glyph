---
name: Simplify code
description: Make code clearer after it works — without changing behaviour.
---
1. Only simplify once the tests are green, and keep them green at every step.
2. Remove duplication, dead code, and needless abstraction or cleverness.
3. Improve names so the code reads plainly; prefer clarity over brevity.
4. Make one small refactor at a time and re-run the tests after each.
5. Do not add new behaviour while refactoring — that needs its own failing test first.
6. Stop when the code is clear; do not gold-plate.
