# ADR-0002: Self-hosted Temporal server with PostgreSQL persistence

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

A network change is a long-running, multi-step process: validation, Terraform plan, a human
approval that can take hours or days, apply, verification, and rollback if something fails.
The platform uses Temporal to orchestrate it: Temporal records every step of a workflow in its own
database, so a crashed worker resumes exactly where it stopped instead of leaving a change half
applied.

Temporal therefore needs a server and a persistence store, both locally (daily development,
integration tests) and later on Kubernetes (kind, then an EKS demo). The local setup should:

- behave like the production setup, so that what is learned and tested locally transfers;
- cost nothing and run offline on a laptop with limited RAM;
- keep secrets out of the repository and follow least privilege.

**How do we run the Temporal server, and where does it store its state?**

## Considered options

1. **Temporal development server** (`temporal server start-dev`): one container, embedded SQLite.
2. **Self-hosted Temporal server with PostgreSQL**: the official `temporalio/server` image, a
   schema migration job, PostgreSQL as the persistence and visibility store, and the Temporal UI.
3. **Temporal Cloud**: managed service, nothing to operate.

## Decision

We choose **option 2: a self-hosted Temporal server backed by PostgreSQL**.

Local setup (`docker-compose.yml`):

- **One PostgreSQL 17 instance, separate databases and users**: `netops` (application, owned by
  user `netops`) and `temporal` + `temporal_visibility` (owned by user `temporal`). `CONNECT` is
  revoked from `PUBLIC`, so each user reaches only its own databases. The superuser is for
  administration only.
- **Schema migration as a one-shot job** (`temporalio/admin-tools`, `temporal-sql-tool`) that must
  complete successfully before the server starts. It is idempotent and runs at every start. The
  server itself never changes the schema.
- **Namespace bootstrap as a one-shot job**: registers the `default` namespace (7-day retention)
  if it does not exist.
- **Pinned image versions** (server 1.32.2, UI 2.59.0), every port bound to `127.0.0.1`,
  passwords read from `.env`.

This follows the current official Temporal compose examples (the older `auto-setup` image, where
the server creates its own schema at start-up, is no longer the recommended pattern).

Option 1 was rejected because it hides the persistence layer: nothing learned about schema
migrations, database users or failure modes would transfer to production. Option 3 was rejected
for cost and because the goal of the project includes operating the platform; it remains a valid
choice for a real production team (see Consequences).

## Consequences

### Positive

- **Same architecture locally and in production**: migration job, then server, then bootstrap
  job is exactly the Kubernetes pattern (a `Job` or Helm hook before a `Deployment`), and
  PostgreSQL becomes Amazon RDS on AWS.
- **Least privilege from day one**: dedicated database users, no `CREATEDB` for Temporal,
  read-only mounted scripts, non-root server image.
- **Failures are visible early**: a failed migration blocks the start-up instead of a server
  restarting in a loop.
- **Free and offline**: about 200 MB of RAM for PostgreSQL and the Temporal server.

### Negative

- **More moving parts** than option 1: five services, two of them one-shot jobs, and scripts to
  maintain.
- **We operate Temporal ourselves**: upgrades of the server and of its schema, backups, and
  version compatibility between server, UI and admin tools are our job.
- **Shared PostgreSQL instance locally**: the application and Temporal compete for the same
  resources. Acceptable for development, not for production.
- **PostgreSQL major upgrades** change the on-disk format and need a planned migration.

### Mitigations

- `make up`, `make reset` and the README hide the extra services behind simple commands.
- Image versions are pinned and Dependabot proposes updates through pull requests; PostgreSQL
  major versions are ignored by Dependabot and handled as a planned migration.
- In production, the application and Temporal get **separate database instances**.
- **Open question for the EKS demo (step 4.6)**: self-hosted Temporal (official Helm chart with
  RDS) or Temporal Cloud. To be decided in a dedicated ADR, based on cost and on the demo goals.

## References

- Temporal compose examples: <https://github.com/temporalio/samples-server/tree/main/compose>
- Temporal Helm charts: <https://github.com/temporalio/helm-charts>
- [ADR-0001](0001-ddd-hexagonal-architecture.md): Temporal sits behind the `workflows/` package.
- Local stack: [`docker-compose.yml`](../../docker-compose.yml), [`README.md`](../../README.md#local-stack).
