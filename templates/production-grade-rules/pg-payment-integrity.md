---
paths:
  - "**/payment*"
  - "**/payroll*"
  - "**/invoice*"
  - "**/stripe*"
  - "**/webhooks/**"
---

# Payment integrity invariants

Three invariants that must hold in every file under these paths.

## 1. Webhooks are idempotent

Deduplicate by the provider's event id (e.g., Stripe's `evt_…` id) before any state mutation. A webhook delivered twice must produce the same final state as a webhook delivered once. Store the event id in a `processed_webhook_events` or equivalent table/KV key and short-circuit on a duplicate.

## 2. Money math is server-authoritative, integer minor units

- All amounts are stored and computed in integer minor units (cents, centavos, pence). Never float.
- The server is the single source of truth for amounts — never trust a client-supplied price or total. Re-derive from the authoritative source (DB row / Stripe price object) on the server side.
- No `parseFloat`, `toFixed`, or multiplication/division of currency amounts.

## 3. State transitions are order-independent

A `charge.succeeded` event must win over `charge.pending` regardless of delivery order. Design state machine transitions so that receiving a terminal event after a non-terminal event is idempotent and correct (i.e., use `MAX(status_rank)` semantics or an explicit transition table, not naive overwrites).

## Standard reference

`~/dotfiles/docs/production-grade-standard.md` row **payment-integrity**: "idempotent webhooks + server-authoritative money math — payment unit/integration suite exit 0, block on criticalPathsTouched."
