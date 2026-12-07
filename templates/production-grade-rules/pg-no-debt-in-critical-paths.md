---
paths:
  - "**/payment*"
  - "**/auth/**"
  - "**/webhooks/**"
  - "supabase/migrations/**"
---

# No suppressions or unresolved debt in critical-path code

The following patterns are **banned** in money, auth, and migration files:

| Pattern | Why banned |
|---------|-----------|
| `as any` | Hides type errors that become runtime bugs in security-sensitive code |
| `@ts-ignore` | Silences the type-checker on exactly the line that needs it most |
| `@ts-nocheck` | Turns off the checker for the whole file |
| `eslint-disable` (any form) | Suppresses linting rules that catch real security/correctness issues |
| `TODO` / `FIXME` | Unresolved debt in code that handles money or auth is a ship-stocker |

## If a suppression is genuinely unavoidable

1. Justify it with a comment on the same line explaining **why** it cannot be fixed now and what the risk surface is.
2. Open a backlog item (TASKS.md or project issue tracker) and reference its id in the comment.

Example of acceptable justification:
```ts
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- Stripe webhook event union; tracked in TASK-042
```

## Automated check

`pg-static-check` (when installed) warns on these patterns during the gate run. The Stop hook treats warnings in critical paths as blocks when `"debtInCriticalPaths": "block"` is set in `test-config.json`.

## Standard reference

`~/dotfiles/docs/production-grade-standard.md` rows **observability** + **sast**: debt suppression in critical paths is an `observability` / `sast` concern, warn → block on criticalPathsTouched.
