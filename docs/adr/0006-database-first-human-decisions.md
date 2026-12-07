# ADR-0006: Human decisions are recorded in the database first, then signalled to the workflow

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

Once a change is planned, its `NetworkChangeWorkflow` waits for a human decision (approve,
reject, cancel) or for the approval timeout. The decision is taken in the API, which checks
roles and the four-eyes principle. Two systems now hold state: PostgreSQL (the change request
and its audit trail) and Temporal (the workflow history).

Writing to both is a **dual write**: if the API records the decision and crashes before
telling the workflow, or tells the workflow and fails to record it, they disagree. There is
also a race: the timer can fire while an approval is being recorded.

Where is a human decision recorded, and how does the workflow learn about it?

## Considered options

1. **Signal only**: the API sends a signal; an activity in the workflow records the decision.
2. **Workflow update**: the API sends a Temporal update; the workflow validates it, records it
   through an activity and returns the result synchronously.
3. **Database first, signal as a wake-up call**: the API records the decision through the
   domain (four-eyes, optimistic locking), then signals; the workflow reads the decision back
   from the database.

## Decision

Option 3.

- The API records the decision with the existing use cases, so every rule stays in the domain
  and the audit trail is written by the same code whatever the entry point.
- The API then sends the `decision_recorded` signal. If sending fails, the request still
  succeeds: the decision is safe in the database.
- The workflow never trusts the signal content. When woken up by the signal **or** by the
  approval timer, it runs `resolve_decision`, which reads the change request: approved,
  rejected or cancelled means go on accordingly; still `planned` means the timer won, and the
  change is expired.
- The domain settles races: an approval after the expiry is refused (`expired` is terminal),
  and an expiry after an approval does nothing.

Option 1 was rejected because the API could not answer "approved" synchronously and the domain
checks would run far from the user. Option 2 is attractive (synchronous answer, no race in the
workflow) but makes every decision depend on Temporal being up, and puts the workflow in the
request path of the API.

## Consequences

### Positive

- One source of truth for decisions and the audit trail: PostgreSQL.
- A lost signal delays the change at worst until the timer fires; it never loses a decision.
- Approvals keep working, with the same rules, if Temporal is briefly unavailable.

### Negative

- If a signal is lost, an approved change waits until the approval timeout before being applied.
- The workflow does one extra database read per decision.

### Mitigations

- Signal failures are logged and counted (metric), so a lost signal is visible.
- A reconciliation job can later re-signal approved changes whose workflow is still waiting.

## References

- [Temporal: signals, queries and updates](https://docs.temporal.io/encyclopedia/workflow-message-passing)
- [docs/workflows.md](../workflows.md), [ADR-0002](0002-self-hosted-temporal-on-postgresql.md)
