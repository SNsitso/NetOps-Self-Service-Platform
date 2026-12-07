# ADR-0011: NetBox is the source of truth for addresses and names, checked before the plan and updated after completion

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

The platform changes the network, but it does not know the company's address plan: which
networks exist, which hosts are real, which addresses are reserved, which name belongs to which
address. That knowledge lives in an IPAM / DDI tool; here, NetBox. Without it:

- a requester can point a DNS name at an address that belongs to nobody, or at a host that was
  decommissioned, and the policy rules of the domain cannot see it;
- a name can silently move from one host to another;
- after a change, NetBox no longer matches the network, so the next person who trusts NetBox
  makes a mistake (drift).

Where in the flow should NetBox be read and written, and what happens when it is down?

## Considered options

1. **No integration**: the platform's own rules only.
2. **Check at submission, in the API**: the request is refused at once with the NetBox reason.
3. **Check in the workflow just before the plan, update NetBox after completion.**
4. **NetBox drives the network**: Terraform configuration generated from NetBox (or the
   netbox-dns plugin as the DNS master).

## Decision

Option 3, behind a `NetworkInventory` port with a NetBox adapter (REST API, v2 `Bearer nbt_...`
tokens, legacy `Token` accepted).

- **Before the plan** (`plan_change` activity), creations are checked (deletions never: they
  are how drift gets cleaned up):
  - INV-001: the address of an A/AAAA record is in a prefix recorded in NetBox;
  - INV-002: the name is not already the name of another address;
  - INV-003: the address does not already carry another name;
  - INV-004: a load balancer backend is a recorded, `active` address.
  A broken rule is a permanent error: the change is rejected by `system` with the reasons and
  the requester is notified. NetBox unreachable is a transient error: the plan is retried.
- **After completion** (new `record_in_inventory` activity, behind `workflow.patched`): the
  name is set on the address (created with the mask of its prefix if NetBox did not have it),
  or released on deletion; backend changes are written in the address journal. Every write
  checks the current value first, so a retry changes nothing. Retried for about a day; if
  NetBox still refuses, the change stays live (the network is right) and an error is logged
  for a person to reconcile.
- **Optional**: without `NETOPS_NETBOX_URL`, nothing is checked or recorded. Only the global
  table (no VRF) is used.
- **Not covered**: CNAME records and firewall rules (no core NetBox model; firewall peers are
  often outside the company).

Option 1 was rejected: the most common real-world mistakes (wrong or reserved address, name
reused) stay invisible. Option 2 was rejected: the API would fail when NetBox is down
(ADR-0006 keeps the API independent of other systems) and a check at submission may be days
old when the change is applied. Option 4 is a larger redesign (NetBox would own the desired
state); it can come later on top of this port.

## Consequences

### Positive

- Changes that contradict the address plan are refused before anything is planned.
- NetBox stays true after every change, with a journal entry pointing to the change request.
- NetBox maintenance never blocks submissions and never undoes a live change.

### Negative

- A refusal arrives asynchronously (seconds later), not in the response to the submission.
- One more system to run locally (NetBox, its PostgreSQL and Valkey: about 1 GB of memory).
- The check and the apply are not atomic: NetBox can change between them.

### Mitigations

- The portal and the progress endpoint show the rejection and its reason as soon as it happens.
- NetBox is a separate, optional compose project (`make netbox-up`).
- The check runs at plan time, right before the approver sees the plan; the plan fingerprint
  (ADR-0010) protects the apply from network drift.

## References

- NetBox REST API and v2 tokens: https://netboxlabs.com/docs/netbox/models/users/token
- [ADR-0006](0006-database-first-human-decisions.md), [ADR-0010](0010-terraform-runs-in-isolated-workspaces.md)
