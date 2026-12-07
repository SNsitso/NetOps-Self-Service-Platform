# Architecture Decision Records

An Architecture Decision Record (ADR) captures **one** significant architecture decision: its
context, the options considered, the choice made and its consequences, both positive and negative.

## Rules

- One decision per ADR, numbered in order: `NNNN-short-slug.md`.
- Start from [`template.md`](template.md).
- An ADR is proposed in a pull request; it becomes **Accepted** when the pull request is merged.
- An accepted ADR is **never rewritten**. If the decision changes, a new ADR supersedes it and
  the old one is marked `Superseded by ADR-NNNN`. The history of the reasoning is kept.

## Index

| ADR | Title | Status |
| --- | --- | --- |
| [0001](0001-ddd-hexagonal-architecture.md) | Domain-Driven Design with a hexagonal architecture | Accepted |
| [0002](0002-self-hosted-temporal-on-postgresql.md) | Self-hosted Temporal server with PostgreSQL persistence | Accepted |
| [0003](0003-self-service-portal-htmx-jinja2.md) | Server-rendered self-service portal with FastAPI, Jinja2 and HTMX | Accepted |
| [0004](0004-api-first-openapi-contract.md) | API-first with a hand-written OpenAPI contract and Problem Details errors | Accepted |
| [0005](0005-personal-api-keys-with-roles.md) | Personal API keys with roles, stored as SHA-256 digests | Accepted |
| [0006](0006-database-first-human-decisions.md) | Human decisions are recorded in the database first, then signalled to the workflow | Accepted |
| [0007](0007-portal-sessions-with-api-key-cookie.md) | Portal sign-in with the personal API key in a hardened cookie | Accepted |
| [0008](0008-terraform-tested-without-a-cloud-emulator.md) | Terraform is tested with simulated providers; real applies only in a sandbox | Accepted |
| [0009](0009-foundation-and-change-terraform-modules.md) | Foundation modules owned by the platform, one small module per kind of change | Accepted, amended by 0010 |
| [0010](0010-terraform-runs-in-isolated-workspaces.md) | Each change runs in an isolated Terraform workspace with one state per managed resource | Accepted |
| [0011](0011-netbox-source-of-truth.md) | NetBox is the source of truth for addresses and names, checked before the plan and updated after completion | Accepted |
