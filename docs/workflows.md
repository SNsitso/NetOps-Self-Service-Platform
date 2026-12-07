# Network change workflow (Temporal)

This document explains how a validated change request is carried out: planned, approved,
applied, verified and, if needed, rolled back. It is written before the code, like the API
contract, and is the reference for `src/netops/workflows/`.

## Why a workflow engine

Carrying out a network change takes from minutes to days: a Terraform plan, then a human
approval that can wait for a weekend, then an apply, a verification and maybe a rollback.
Along the way, processes restart, networks fail and cloud APIs throttle.

Written as plain code in the API, this would need hand-made state machines, cron jobs to
resume stuck changes, retry loops and timeout tables. [Temporal](https://temporal.io) gives
all of that as a guarantee: the workflow code is written as if nothing could fail, and
Temporal makes it **durable** (see [ADR-0002](adr/0002-self-hosted-temporal-on-postgresql.md)).

## Temporal concepts, applied to this project

| Concept | What it is | In this project |
| --- | --- | --- |
| **Workflow** | Durable, deterministic function. Its progress is recorded as an event history; after a crash it is *replayed* from that history and continues where it stopped | `NetworkChangeWorkflow`: one execution per change request |
| **Activity** | Ordinary function that does the side effects (database, Terraform, network). Can fail and be retried; its result is recorded in the history | Status transitions in PostgreSQL, `terraform plan/apply`, connectivity checks, notifications |
| **Worker** | Process that polls a task queue and runs workflow and activity code. Temporal itself never runs our code | `netops.worker` (`make worker`), task queue `network-changes` |
| **Workflow id** | Business identifier, unique among running workflows | `change-request-<uuid>`: starting the same change twice is impossible |
| **Signal** | Asynchronous message sent to a running workflow | `decision_recorded`: an approver approved, rejected or cancelled the change |
| **Query** | Synchronous, read-only look at a running workflow's state | `progress`: the current stage (planning, awaiting approval, applying...) |
| **Timer / timeout** | Durable sleep: survives worker restarts, lasts days if needed | Approval timeout (72 hours by default): the change expires |
| **Retry policy** | How an activity is retried: interval, backoff, maximum attempts, non-retryable errors | One policy per kind of activity, see below |
| **Determinism** | Replaying the same history must take the same decisions | No I/O, clock, randomness or threads in workflow code; see rules below |

## The workflow, step by step

```mermaid
sequenceDiagram
    autonumber
    actor Alice as Alice (requester)
    actor Bob as Bob (approver)
    participant API
    participant DB as PostgreSQL
    participant WF as NetworkChangeWorkflow
    participant ACT as Activities
    participant NB as NetBox
    participant NET as Network (Terraform)

    Alice->>API: POST /change-requests
    API->>DB: store (validated)
    API->>WF: start (id = change-request-<uuid>)
    WF->>ACT: plan_change
    ACT->>NB: INV-xxx checks (if configured)
    ACT->>NET: terraform plan
    ACT->>DB: planned + plan summary
    Note over WF: wait for a decision (timer: 72 h)
    Bob->>API: POST /{id}/approve
    API->>DB: approved (four-eyes, optimistic locking)
    API-->>WF: signal decision_recorded
    WF->>ACT: resolve_decision (read the database)
    WF->>ACT: apply_change
    ACT->>DB: applying
    ACT->>NET: terraform apply
    WF->>ACT: verify_change
    ACT->>DB: verifying
    ACT->>NET: connectivity / DNS check
    alt verification passed
        WF->>ACT: complete_change
        ACT->>DB: completed
        WF->>ACT: record_in_inventory
        ACT->>NB: name + journal entry
    else apply or verification failed
        WF->>ACT: rollback_change (compensation)
        ACT->>NET: restore previous state
        ACT->>DB: rolled_back (or rollback_failed)
    end
    WF->>ACT: notify
```

Outcomes other than approval end the workflow early:

| Event | Status | How |
| --- | --- | --- |
| Rejected or cancelled by a person | `rejected` / `cancelled` | Recorded by the API, then signalled; the workflow ends without touching the network |
| NetBox or the network refuses to plan the change | `rejected` (by `system`) | A broken inventory rule (`INV-xxx`, [ADR-0011](adr/0011-netbox-source-of-truth.md)), a permanent plan error (resource already exists, name not managed by the platform) or 5 failed attempts: `refuse_change` records the reason, the requester is notified, nothing is applied |
| Nobody decides in time | `expired` | The deadline passes; `expire_if_undecided` expires the change only if it is still `planned` (an approval that won the race stands) |
| Apply or verification fails | `rolled_back` | Compensation: the previous state is restored (Saga pattern) |
| Rollback fails too | `rollback_failed` | The workflow ends and alerts: a person must step in (runbook) |

## Who decides: the database, not the signal

Human decisions are recorded **in the database first** by the API (with the four-eyes rule
and optimistic locking), and only then signalled. The signal is a wake-up call, not the
decision itself: the workflow always reads the decision back from the database
(`resolve_decision`). See [ADR-0006](adr/0006-database-first-human-decisions.md).

The approval deadline is fixed when the plan is ready (72 hours by default, an input of the
workflow): a signal that turns out to be early or duplicated sends the workflow back to sleep
until the same deadline, it never restarts the countdown. The `progress` query returns the
deadline so the portal can show it.

This makes the system correct even when a signal is lost (API crash between the commit and
the signal): the workflow finds the decision when its timer fires. And an approval that
arrives after the expiry is refused by the domain (`expired` cannot become `approved`).

## Activities and retry policies

Activities are synchronous functions run in the worker's thread pool, because the database
layer is synchronous. Every activity is **idempotent**: Temporal may run it again after a
timeout even if the first attempt succeeded, so each one checks the current status first
(moving to a status the change already has is a no-op).

| Activity | Side effect | Retries | Non-retryable |
| --- | --- | --- | --- |
| `plan_change` | NetBox checks (if configured), then `terraform plan`, status `planned` | 5 attempts, backoff from 2 s | domain errors, inventory rule broken, permanent provisioning errors |
| `refuse_change` | after a failed plan: status `rejected`, actor `system`, with the cause | unlimited | domain errors |
| `resolve_decision` | reads the decision recorded by the API | unlimited, backoff capped at 1 min | domain errors |
| `expire_if_undecided` | at the deadline: expires the change if it is still `planned`, otherwise returns the decision | unlimited, backoff capped at 1 min | domain errors |
| `apply_change` | status `applying`, `terraform apply` | 3 attempts (apply converges, but a failing provider should not be hammered) | domain errors, provisioning errors |
| `verify_change` | status `verifying`, post-change checks; a failed check **raises**, so the retry policy absorbs flaky checks | 3 attempts (checks can be flaky right after a change) | none |
| `complete_change` | status `completed` | unlimited | domain errors |
| `record_in_inventory` | after completion: name set or released in NetBox, journal entry (no-op without NetBox) | about a day (150 attempts, backoff capped at 10 min); on final failure the change stays live and an error is logged for a person to reconcile | NetBox rejecting the update |
| `rollback_change` | restore the previous state, status `rolled_back` | 5 attempts; on final failure, `mark_rollback_failed` records `rollback_failed` | domain errors, provisioning errors |
| `notify_requester` | message to the requester | 3 attempts; a failed notification never fails the change | domain errors |

Each activity also has a `start_to_close_timeout`, so a hung Terraform process is detected and
retried instead of blocking the change forever.

### How errors are sorted

The activities translate errors for Temporal, because only they know what an error means:

| Error | Example | Retried? |
| --- | --- | --- |
| Business error (`DomainError`, `NotFoundError`) | invalid status transition | No: it would fail the same way every time |
| Permanent provisioning error | permission denied, resource already exists | No |
| Inventory rule broken, NetBox refusing the token or the payload | `INV-004`, HTTP 403, HTTP 400 | No |
| NetBox unreachable or overloaded | timeout, HTTP 429 or 5xx | Yes |
| Transient provisioning error | API throttled, timeout | Yes, with the activity's retry policy |
| Anything else | database briefly unavailable | Yes |

### Simulating failures

With the default fake provisioner (`NETOPS_PROVISIONER=fake`), the fake network can simulate failures. Put one of these
markers in the justification of a change request to watch retries and compensation in the
Temporal UI: `[simulate:flaky-apply]` (two throttled attempts, then success),
`[simulate:apply-failure]`, `[simulate:verify-failure]`, `[simulate:rollback-failure]`.

## Determinism rules for workflow code

The workflow function is replayed from its history after every restart. Replay must take the
same path, so workflow code must not:

- do I/O (database, HTTP, files, Terraform): that is what activities are for;
- read the system clock or sleep: use `workflow.now()` and `workflow.wait_condition(..., timeout=...)`;
- use randomness or generate UUIDs: use `workflow.random()` / `workflow.uuid4()`, or pass values in;
- start threads, or iterate over sets in an order that can change.

The Python SDK runs workflows in a **sandbox** that catches most mistakes, and the tests replay
recorded histories to detect non-deterministic changes before they reach production.

Changing a deployed workflow (adding a step) must keep old histories replayable: new code paths
are guarded with `workflow.patched("change-id")`.

### Example: `skip-apply-when-cancelled`

Linking the API to the workflow opened a race: a change can be cancelled between the moment the
workflow reads the approval and the moment `apply_change` runs. `apply_change` now returns
`False` when the change was cancelled in the meantime, and the workflow ends as `cancelled`
without touching the network. Older histories recorded `apply_change` returning nothing, so the
new branch is guarded:

```python
applied = await workflow.execute_activity(...apply_change...)
if workflow.patched("skip-apply-when-cancelled") and applied is False:
    return "cancelled"
```

On replay of an old history, `patched()` returns `False` and the old path is taken; new
executions record a marker and take the new path. Both generations of histories are kept in
`tests/workflows/histories/` (`*-v1.json`, `*-v2.json`) and replayed in CI. Once no workflow
started before the patch is still running, the guard can be replaced by
`workflow.deprecate_patch()`, then removed.

## Ports

The workflow drives the application layer through two new ports, so the Temporal code never
imports the database or Terraform directly (enforced by import-linter):

- `NetworkProvisioner`: `plan`, `apply`, `verify`, `rollback`. Two adapters, chosen by
  `NETOPS_PROVISIONER`: `fake` (in memory, default) and `terraform`, which runs Terraform in an
  isolated workspace per call ([ADR-0010](adr/0010-terraform-runs-in-isolated-workspaces.md)):
  the plan ends with a fingerprint, the apply refuses a network that changed since the
  approval, verification is a plan that must show no change, rollback destroys or re-creates
  the resource. The workflow code is the same for both.
- `NetworkInventory`: the source of truth (NetBox adapter, optional), read before the plan and
  written after completion ([ADR-0011](adr/0011-netbox-source-of-truth.md)). Recording it is a
  separate activity, added with `workflow.patched("record-in-inventory")`: workflows started
  before it replay their old history unchanged (recordings `*-v3.json` cover the new path).
- `ChangeOrchestrator`: used by the API to start the workflow of a validated change, to
  signal decisions and to query progress. Implemented with the Temporal client
  (`infrastructure/temporal.py`), which knows the workflow only by its name: the API process
  never imports workflow code.

Starting a workflow is idempotent: the workflow id is `change-request-<uuid>` and a second start
returns the running execution (`USE_EXISTING`) or is refused once it is finished
(`REJECT_DUPLICATE`). The API never fails because Temporal is down: the change is already in
the database, a missed signal is caught up at the approval deadline, and
`netops change-requests resume` starts the workflows that were never started. Only the
`progress` endpoint, which needs the workflow itself, answers `503`.

## Testing

- **Workflow tests** run against Temporal's time-skipping test server: a 72-hour approval
  timeout is tested in milliseconds. Activities are replaced by test doubles to force every
  path (rejection, expiry, apply failure, verification failure, rollback failure).
- **Activity tests** run the real activity code with in-memory adapters.
- **Replay tests** replay histories recorded from real runs (`tests/workflows/histories/`:
  completed, rolled back, expired) with the current code. A change that would break the
  workflows already running in production fails CI with a `NondeterminismError`. After an
  intended change guarded with `workflow.patched()`, add new recordings with
  `make record-histories` and keep the old ones.
- **API to workflow test**: an HTTP request goes through the real Temporal client adapter, a
  worker and the real activities until the change is completed; the adapter reports an
  unreachable server as unavailable.
- **Durability test**: the worker running a workflow stops while it waits for approval; a new
  worker rebuilds the state from the history and finishes the change, without planning again.
