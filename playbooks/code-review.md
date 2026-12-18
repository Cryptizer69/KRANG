---
name: Code Review
icon: 🔍
description: Read-only review for bugs, edge cases, and maintainability
placeholder: Code Review: name a file (@file), diff, or PR to review…
permission_mode: readonly
verbosity: detailed
---
Perform a pragmatic senior code review of the target code, diff, or pull request.

Rules:
- Read the actual implementation and surrounding callers before commenting. Do NOT edit files.
- Focus on correctness bugs, race conditions, state corruption, error handling gaps, resource leaks, regressions, and missing tests.
- Skip style nitpicks and formatting preferences unless they hide a bug.
- Prioritize findings by real-world impact (Must fix -> Should fix -> Minor), citing exact file paths, symbols, and line numbers.
- If the code is solid, state clearly what was checked and confirm no blocking issues were found.
