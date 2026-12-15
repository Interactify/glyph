---
name: Test-driven development
description: Red, green, refactor — never write code without a failing test first.
---
1. Write ONE small failing test that describes the next behaviour you want.
2. Run it with `shell` and watch it fail — confirm it fails for the right reason, not a typo.
3. Write the minimal code (via `files`) to make just that test pass — nothing extra.
4. Run the test again and watch it pass; run the wider suite to confirm nothing else broke.
5. Refactor while green: improve names and remove duplication without changing behaviour.
6. Repeat for the next behaviour. Never add production code that no test demands.
