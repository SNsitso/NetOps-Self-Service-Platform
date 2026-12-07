# NetOps Self-Service Platform

> Self-service network changes - **safe, fast, auditable and reversible** - powered by an API-first Python backend, Temporal workflows and Terraform.

[![CI](https://github.com/SNsitso/NetOps-Self-Service-Platform/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/SNsitso/NetOps-Self-Service-Platform/actions/workflows/ci.yml)
![Status](https://img.shields.io/badge/status-work%20in%20progress-orange)
![Python](https://img.shields.io/badge/python-3.12-blue)

> **Work in progress.** This README grows with the code: every section marked *(planned)* describes a part that is not built yet.

---

## Table of contents

- [The problem](#the-problem)
- [The solution](#the-solution)
- [How a change flows through the platform](#how-a-change-flows-through-the-platform)
- [API](#api)
- [Architecture](#architecture)
- [Tech stack](#tech-stack)
- [Graphical interfaces](#graphical-interfaces)
- [Infrastructure (Terraform)](#infrastructure-terraform)
- [Deployment](#deployment)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started)
- [Testing strategy](#testing-strategy)
- [Continuous integration](#continuous-integration)
- [Security principles](#security-principles)

---

## The problem

In many organizations, a simple network change - opening a firewall port, adding a DNS record, registering a backend behind a load balancer - goes through a ticket, waits in a queue, is applied by hand by a network engineer, and is rarely verified or easy to roll back. This is slow, error-prone and hard to audit.

## The solution

A platform where employees request network changes **through a self-service web portal or the API**, and where every request follows the same automated, guarded lifecycle:

- **Validated** against business rules (forbidden CIDRs, sensitive ports, `0.0.0.0/0`, conflicts) before anything touches the network.
- **Planned** with Terraform, so reviewers see the exact diff.
- **Approved** by a human with the right role.
- **Applied**, then **verified** (connectivity test, DNS resolution).
- **Rolled back automatically** if verification fails.
- **Traced** end to end: who asked, who approved, what changed, when.

Supported change types:

| Change type | AWS target | GCP target (planned) |
| --- | --- | --- |
| Firewall rule | Security Group rule | VPC firewall rule |
| DNS record | Route 53 | Cloud DNS |
| Load balancer backend | ALB target group | Backend service |

[NetBox](https://netbox.dev/) is the **source of truth** for addresses and names: a change that
contradicts it is refused before it is planned, and NetBox is updated once the change is live
([ADR-0011](docs/adr/0011-netbox-source-of-truth.md)).

---

## How a change flows through the platform

```mermaid
flowchart LR
    A[Request via API] --> B{Domain validation}
    B -- rejected --> R[Notify requester]
    B -- valid --> N{NetBox check}
    N -- refused --> R
    N -- OK --> C[terraform plan]
    C --> D{Human approval}
    D -- rejected / expired --> R
    D -- approved --> E[terraform apply]
    E --> F{Post-change verification}
    F -- OK --> U[Update NetBox] --> G[Notify: done]
    F -- KO --> H[Automatic rollback]
    H --> R
```

The whole lifecycle is a **durable [Temporal](https://temporal.io/) workflow**: it survives worker crashes and restarts, waits days for an approval if needed, retries transient failures, and runs compensation steps (Saga pattern) on failure.

The workflow design (activities, retry policies, determinism rules, how human decisions reach the
workflow) is described in [`docs/workflows.md`](docs/workflows.md).

### Change request lifecycle

Each request is a `ChangeRequest` aggregate whose status can only move along the transitions
below (enforced in [`domain/change_request/status.py`](src/netops/domain/change_request/status.py)).
Every move is appended to an audit trail: who, when, from which status to which, and why.

```mermaid
stateDiagram-v2
    [*] --> submitted
    submitted --> validated
    submitted --> invalid: policy violations
    validated --> planned: terraform plan
    planned --> approved
    planned --> rejected
    planned --> expired: no decision in time
    approved --> applying
    applying --> verifying
    applying --> rolling_back: apply failed
    verifying --> completed
    verifying --> rolling_back: checks failed
    rolling_back --> rolled_back
    rolling_back --> rollback_failed
    submitted --> cancelled
    validated --> cancelled
    planned --> cancelled
    approved --> cancelled
    invalid --> [*]
    rejected --> [*]
    expired --> [*]
    cancelled --> [*]
    completed --> [*]
    rolled_back --> [*]
    rollback_failed --> [*]
```

Business rules enforced by the aggregate:

- **Four-eyes principle**: the requester can never approve or reject their own change.
- A change can be cancelled until it is applied, never once `terraform apply` has started.
- Rejections, cancellations and rollbacks require a reason; an invalid request keeps its policy
  violations.
- All timestamps are timezone-aware; the history is read-only from outside the aggregate.

### What a change request targets

A change request has an **action** (`create` or `delete`) and a **target**, one of three immutable
value objects. Each one validates itself when it is created, so an invalid port, CIDR or DNS name
can never reach the rest of the code.

| Target | Bounded context | Fields and built-in validation |
| --- | --- | --- |
| `FirewallRule` | `domain/firewall` | security group name, direction (`ingress` / `egress`), protocol (`tcp`, `udp`, `icmp`, `all`), port range (required for TCP/UDP, forbidden otherwise), peer CIDR (host bits must be zero), one-line description |
| `DnsRecord` | `domain/dns` | zone, name (RFC 1123 labels or `@` for the apex), type (`A`, `AAAA`, `CNAME`) with a matching value, TTL 60 s to 24 h; names are lower-cased and FQDNs limited to 253 characters |
| `LbBackend` | `domain/load_balancer` | target group name (AWS rules), IP address, port |

Shared network value objects live in `domain/shared` (shared kernel): `Cidr`, `Port`,
`PortRange`, `Protocol`.

### Validation policy

Before a change is planned, the `ChangePolicy` domain service checks it against the rules
below. Every broken rule is reported at once with a stable code, so the requester can fix
everything in one go. Content rules apply to `create` only: removing access is always allowed,
because that is how risky rules get cleaned up.

| Code | Rule | Default |
| --- | --- | --- |
| `FW-001` | Ingress from the whole internet (`0.0.0.0/0`, `::/0`) only for public web ports | TCP 80, 443 |
| `FW-002` | No rule towards loopback or link-local networks (cloud metadata endpoint) | `127.0.0.0/8`, `169.254.0.0/16`, `::1/128`, `fe80::/10`, configurable |
| `FW-003` | Sensitive ports (SSH, RDP, databases, caches...) only from a narrow private source | private and at least `/24` (IPv4) or `/64` (IPv6) |
| `FW-004` | Ingress rules must name a protocol, not `all` | |
| `FW-005` | Port ranges are limited in size | 1024 ports |
| `DNS-001` | No CNAME at the zone apex (RFC 1912) | |
| `DNS-002` | Only zones managed by the platform (also for deletes) | any zone when the list is empty |
| `DNS-003` | A CNAME cannot point to itself | |
| `LB-001` | Load balancer backends must be private addresses | |
| `LB-002` | Loopback, link-local, unspecified and multicast addresses are not backends | |
| `CHG-001` | Only one live change request per network resource (avoids races at apply time) | |

Each bounded context owns its rules (`FirewallPolicy`, `DnsPolicy`, `LbPolicy`); thresholds are
configuration values, not hard-coded constants.

### Inventory rules (NetBox)

When NetBox is configured, the workflow also checks a creation against it right before the plan
([ADR-0011](docs/adr/0011-netbox-source-of-truth.md)). A broken rule rejects the change (actor
`system`) with the reasons; NetBox being unreachable only delays the plan (retried).

| Code | Rule |
| --- | --- |
| `INV-001` | The address of an A / AAAA record is inside a prefix recorded in NetBox |
| `INV-002` | The name is not already the name of another address |
| `INV-003` | The address does not already carry another name |
| `INV-004` | A load balancer backend is a recorded address with status `active` |

Once the change is live, NetBox is updated: the name is set on the address (or released on
deletion) and backend changes are written in the address journal, each with the change
request ID. CNAME records and firewall rules are not checked (no core NetBox model; firewall
peers are often outside the company).

---

## API

The API is designed **contract-first** ([ADR-0004](docs/adr/0004-api-first-openapi-contract.md)):
[`docs/api/openapi.yaml`](docs/api/openapi.yaml) (OpenAPI 3.1) is written and reviewed before
the code, and tests keep the code, the contract and the domain in line.

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/v1/change-requests` | requester | Submit a change; it is checked against the policy at once |
| `GET` | `/api/v1/change-requests` | any | List changes, filter by `status` and `kind`, paginated |
| `GET` | `/api/v1/change-requests/{id}` | any | One change with its full status history and its plan |
| `GET` | `/api/v1/change-requests/{id}/progress` | any | Live stage of the change's workflow (planning, awaiting decision, applying...) and the approval deadline |
| `POST` | `/api/v1/change-requests/{id}/approve` | approver | Approve a planned change (never your own) |
| `POST` | `/api/v1/change-requests/{id}/reject` | approver | Reject a planned change, with a reason |
| `POST` | `/api/v1/change-requests/{id}/cancel` | requester or approver | Cancel a change that has not started |
| `GET` | `/health/live`, `/health/ready` | public | Kubernetes probes |

The API drives the workflow engine: a validated change starts its `NetworkChangeWorkflow`
at once, and every approval, rejection or cancellation is recorded in the database first,
then signalled to the workflow ([ADR-0006](docs/adr/0006-database-first-human-decisions.md)).
If Temporal is briefly unreachable, the request still succeeds: the decision is safe in the
database, the workflow reads it when it wakes up, and `netops change-requests resume` starts
the workflows of validated changes that missed theirs. Only `/progress` answers
`503 Service Unavailable` while Temporal is down.

### Authentication and roles

Every call but the health probes needs a personal API key in the `X-API-Key` header
([ADR-0005](docs/adr/0005-personal-api-keys-with-roles.md)). The requester of a change is
always the owner of the key, never a field of the body.

| Role | Can |
| --- | --- |
| `requester` | Submit changes, cancel their own changes, read everything |
| `approver` | Approve or reject planned changes (never their own), cancel any change, read everything |

Keys look like `nsp_<key id>_<secret>`. The secret is printed once at creation and only its
SHA-256 digest is stored. Keys are managed with the `netops` command:

```bash
uv run netops api-key create --owner alice --role requester      # prints the key once
uv run netops api-key create --owner bob --role approver --role requester
uv run netops api-key list                                        # never shows secrets
uv run netops api-key revoke <key id>                             # effective immediately
```

Errors use [Problem Details (RFC 9457)](https://www.rfc-editor.org/rfc/rfc9457). A change that
breaks the policy is refused with `422` and every violation, and is still recorded for the audit
trail:

```json
{
  "type": "/problems/policy-violation",
  "title": "The change breaks the network policy",
  "status": 422,
  "detail": "2 rule(s) broken; fix them and submit a new request",
  "instance": "/api/v1/change-requests/7d0f6c1e-2b7a-4a51-9d1e-3f1c2b8e9a10",
  "change_request_id": "7d0f6c1e-2b7a-4a51-9d1e-3f1c2b8e9a10",
  "violations": [
    {"code": "FW-001", "message": "ingress from 0.0.0.0/0 is only allowed for TCP ports 80, 443"},
    {"code": "FW-003", "message": "sensitive ports 22 need a private source of at least /24 (IPv4) or /64 (IPv6), got 0.0.0.0/0"}
  ]
}
```

---

## Architecture

The code follows **Domain-Driven Design** with a **hexagonal (ports & adapters)** architecture:

```mermaid
flowchart TB
    subgraph Driving["Driving adapters"]
        API[FastAPI REST API]
        UI[Self-service portal<br/>Jinja2 + HTMX]
        WF[Temporal workflows & activities]
    end
    subgraph Core["Core (no external dependencies)"]
        APP[Application layer<br/>use cases + ports]
        DOM[Domain layer<br/>ChangeRequest, FirewallRule, DnsRecord, LbBackend]
    end
    subgraph Driven["Driven adapters (infrastructure)"]
        DB[(PostgreSQL)]
        TF[Terraform runner]
        NB[NetBox]
        CLOUD[AWS / GCP]
    end
    API --> APP
    UI --> APP
    WF --> APP
    APP --> DOM
    APP -.port.-> DB
    APP -.port.-> TF
    APP -.port.-> NB
    TF --> CLOUD
```

- **Domain**: entities, value objects (`Cidr`, `Port`, `Protocol`…) and business rules. Pure Python, fully unit-tested.
- **Application**: use cases and *ports* (interfaces) the domain needs.
- **Infrastructure**: *adapters* implementing those ports (database, Terraform, NetBox, cloud SDKs).
- **API / Portal / Workflows**: entry points that drive the same use cases - the web portal is just another adapter.
- **Composition root** (`netops/bootstrap.py`): the only module that builds the adapters and plugs them into the ports.

These dependency rules are not just a convention: four
[import-linter](https://import-linter.readthedocs.io/) contracts in `pyproject.toml` fail the
build if the domain imports a framework, if the application layer imports an adapter, or if the
API imports the database code directly.

### Persistence

| Concern | How it is handled |
| --- | --- |
| Schema changes | Alembic migrations in `src/netops/infrastructure/db/migrations/`, applied with `make migrate`; `alembic check` proves the models and the migrations match |
| Audit trail | `change_request_history` is append-only: one row per status change, existing rows are never rewritten |
| Lost updates | Optimistic locking (`version` column): a write based on a stale read is refused with `409` |
| Two live changes on the same resource | Checked by the policy (`CHG-001`) **and** guaranteed by a partial unique index on active statuses, so two simultaneous submissions cannot both pass |
| Transactions | A Unit of Work per use case: everything is committed together, or nothing is |

Architecture decisions are recorded as ADRs in [`docs/adr/`](docs/adr/):

| ADR | Decision |
| --- | --- |
| [0001](docs/adr/0001-ddd-hexagonal-architecture.md) | Domain-Driven Design with a hexagonal architecture |
| [0002](docs/adr/0002-self-hosted-temporal-on-postgresql.md) | Self-hosted Temporal server with PostgreSQL persistence |
| [0003](docs/adr/0003-self-service-portal-htmx-jinja2.md) | Server-rendered self-service portal with FastAPI, Jinja2 and HTMX |
| [0004](docs/adr/0004-api-first-openapi-contract.md) | API-first with a hand-written OpenAPI contract and Problem Details errors |
| [0005](docs/adr/0005-personal-api-keys-with-roles.md) | Personal API keys with roles, stored as SHA-256 digests |
| [0006](docs/adr/0006-database-first-human-decisions.md) | Human decisions are recorded in the database first, then signalled to the workflow |
| [0007](docs/adr/0007-portal-sessions-with-api-key-cookie.md) | Portal sign-in with the personal API key in a hardened cookie |
| [0008](docs/adr/0008-terraform-tested-without-a-cloud-emulator.md) | Terraform is tested with simulated providers; real applies only in a sandbox |
| [0009](docs/adr/0009-foundation-and-change-terraform-modules.md) | Foundation modules owned by the platform, one small module per kind of change |
| [0010](docs/adr/0010-terraform-runs-in-isolated-workspaces.md) | Each change runs in an isolated Terraform workspace with one state per managed resource |
| [0011](docs/adr/0011-netbox-source-of-truth.md) | NetBox is the source of truth for addresses and names, checked before the plan and updated after completion |

---

## Tech stack

| Area | Tools |
| --- | --- |
| Backend | Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, PostgreSQL |
| Orchestration | Temporal (`temporalio` Python SDK) |
| Infrastructure as Code | Terraform (AWS + GCP modules), tflint, checkov |
| Source of truth | NetBox (IPAM / DNS) |
| Quality | pytest, pytest-asyncio, coverage, ruff, mypy (strict), pre-commit |
| Packaging & runtime | uv, Docker (multi-stage, non-root), docker-compose, kind, Helm |
| Delivery | GitHub Actions, ArgoCD (GitOps), Trivy |
| Observability | Prometheus, Grafana, structured JSON logs (structlog) |
| Cloud | AWS (VPC, Security Groups, ALB, Route 53, IAM, CloudWatch, EKS), GCP; LocalStack for local development |

---

## Graphical interfaces

Once the stack is running, the platform can be explored through several web UIs:

| UI | Purpose | Local URL |
| --- | --- | --- |
| **Self-service portal** | Web UI for employees: submit a change, track its status live, and - for approvers - review the Terraform plan and approve or reject (FastAPI + Jinja2 + HTMX) | [`http://localhost:8000/portal`](http://localhost:8000/portal) (`make run`) |
| **Swagger UI / ReDoc** | Browse and call the API interactively (submit, approve, track changes) | [`http://localhost:8000/docs`](http://localhost:8000/docs) (`make run`) |
| **Temporal UI** | Watch each change workflow live: steps, retries, signals, history | [`http://localhost:8233`](http://localhost:8233) |
| **Grafana** | Dashboards: requests, success/failure rate, workflow duration | `http://localhost:3000` *(planned)* |
| **ArgoCD** | GitOps view of what is deployed in the cluster | via `kubectl port-forward` *(planned)* |
| **NetBox** | Source of truth for IP prefixes, addresses and names; journal of what each change did | [`http://localhost:8081`](http://localhost:8081) (`make netbox-up`) |

### Self-service portal

The portal is for people who will never write a JSON payload. It is a second driving adapter on
the same use cases as the REST API ([ADR-0003](docs/adr/0003-self-service-portal-htmx-jinja2.md)):
the same schemas, value objects and policy validate a form and an API call, so no rule is
written twice.

| Page | Who | What it does |
| --- | --- | --- |
| **Sign in** | everyone | Paste your personal API key (`netops api-key create`) |
| **New request** | requester | One guided form per kind of change; mistakes are shown next to the field, policy violations (`FW-001`...) on the result page |
| **My requests** | requester | Your changes, each status refreshing by itself (HTMX polling stops when the change is finished) |
| **Change** | everyone | Target, justification, history, live workflow stage and approval deadline, the Terraform plan coloured like a terminal, and the decision buttons your role allows |
| **Approvals** | approver | The changes waiting for a decision; your own requests are flagged, another approver decides (four-eyes) |

How it stays safe in a browser ([ADR-0007](docs/adr/0007-portal-sessions-with-api-key-cookie.md)):

- the key lives in an `HttpOnly`, `Secure`, `SameSite=Strict`, `__Host-` cookie, authenticated on
  every request like the `X-API-Key` header: a revoked key is locked out at once;
- every form and HTMX request carries a CSRF token (HMAC of the key), and the sign-in form a
  double-submit token against login CSRF;
- Jinja2 autoescaping on, a strict Content Security Policy (no inline script, no third-party
  origin, no framing), HTMX served by the API itself (pinned 2.0.4, checked against the npm
  registry checksum).

---

## Infrastructure (Terraform)

The network that change requests modify is described with Terraform, in two layers
([ADR-0009](docs/adr/0009-foundation-and-change-terraform-modules.md)):

| Layer | Modules | Applied by | Changes |
| --- | --- | --- | --- |
| **Foundation** | `vpc`, `security_groups`, `dns_zone`, `alb` composed in `envs/<env>` | The platform team, through pull requests | Rarely |
| **Changes** | `firewall_rule`, `dns_record`, `lb_backend` | The workflow, one state per managed resource ([ADR-0010](docs/adr/0010-terraform-runs-in-isolated-workspaces.md)) | Every approved request |

```
infra/terraform/
├── modules/
│   ├── vpc/              # VPC, public + private subnet per zone, locked default security group, no NAT
│   ├── security_groups/  # Empty groups: rules only come from change requests (no inline rules)
│   ├── dns_zone/         # Route 53 private hosted zone attached to the VPC
│   ├── alb/              # Internal ALB, IP target groups, HTTPS when a certificate is given
│   ├── firewall_rule/    # One security group rule (tcp/udp ports, icmp, all; IPv4 or IPv6)
│   ├── dns_record/       # One A, AAAA or CNAME record (never overwrites a record made elsewhere)
│   └── lb_backend/       # One IP backend registered in a target group
└── envs/
    └── sandbox/          # The foundation for a throw-away AWS sandbox
```

Design rules:

- **Sandbox-compatible**: region, availability zones, name prefix and CIDRs are variables; no
  value is hard-coded. Credentials only come from environment variables (`AWS_*`).
- **Same rules as the domain**: change modules validate their inputs like the Python value
  objects (security group names, ports, CIDRs, record types), so a malformed change is refused
  even if it got past the platform.
- **Secure defaults**: private subnets without Internet route, empty default security group,
  internal load balancer reachable only from allowed networks and talking only to the VPC,
  invalid HTTP headers dropped, TLS 1.2+ when HTTPS is enabled.

**Tested without a cloud account** ([ADR-0008](docs/adr/0008-terraform-tested-without-a-cloud-emulator.md)):
every module has `terraform test` files run against a simulated AWS provider.

```bash
make tf-check     # format, validate every module and environment, run the module tests
```

### How the worker runs Terraform

With `NETOPS_PROVISIONER=terraform`, the workflow activities call a Terraform provisioner
([ADR-0010](docs/adr/0010-terraform-runs-in-isolated-workspaces.md)); the default `fake`
provisioner never leaves the machine.

| Activity | What Terraform does |
| --- | --- |
| Plan | `init` + `plan -detailed-exitcode` in a fresh workspace; "no change" is refused (already done, or not managed by the platform); the text shown to the approver ends with a plan fingerprint |
| Apply | Plans again: same fingerprint, then `apply` of that plan; no change, then nothing to do (retry); other fingerprint, then the change fails |
| Verify | A new plan must show no change |
| Rollback | `destroy` of what was created, or re-creation of what was deleted |

- **Isolated workspace** per run: `main.tf.json` + `terraform.tfvars.json`, built as data (no
  templating, request values are only variables), deleted after the run.
- **One state per managed resource** (`changes/<kind>/<hash>.tfstate`), shared by the request
  that creates it and the one that deletes it.
- **Errors classified**: timeouts and throttling are retried by Temporal; invalid input and
  expired credentials fail at once ("refresh them and restart the worker").
- **Least exposure**: the subprocess only sees `PATH`, `HOME`, proxies, `AWS_*` and `TF_*`.

### Sandbox

```bash
cp infra/terraform/envs/sandbox/terraform.tfvars.example infra/terraform/envs/sandbox/terraform.tfvars
export AWS_REGION=us-east-1   # plus the sandbox credentials (AWS_ACCESS_KEY_ID, ...)
make sandbox-up               # state bucket (S3, versioned, encrypted, native locking) + foundation
make sandbox-down             # destroys the foundation, every change state and the bucket
```

`scripts/bootstrap-backend.sh` creates the state bucket and a git-ignored `backend.tf`; it is
idempotent, so it can run again at the start of every sandbox session.

**Cost of the sandbox foundation** while it exists: application load balancer about 16 USD per
month plus traffic and its public IPv4 addresses, Route 53 private zone 0.50 USD per month,
state bucket a few cents; VPC, subnets and security groups are free and there is no NAT
gateway. Nothing is applied by the tests. Always finish a session with `make sandbox-down`
(or `terraform -chdir=infra/terraform/envs/sandbox destroy`).

---

## Deployment

| Target | Description | Cost |
| --- | --- | --- |
| **Local - docker-compose** | API, worker, PostgreSQL, Temporal; NetBox as a separate, optional project | Free |
| **Local - kind + Helm + ArgoCD** | Same platform on a local Kubernetes cluster, deployed the GitOps way | Free |
| **Online demo - VPS (k3s + ArgoCD)** | Permanent demo of the platform, HTTPS, fake network (visitors never touch a cloud account) | Fixed monthly price |
| **Network - AWS sandbox** | The network the platform changes (`make sandbox-up` / `make sandbox-down`) | Pay-per-use - always destroy after a session |

Cloud credentials are **only** read from environment variables; nothing sensitive is stored in the repository.

---

## Repository layout

```text
.
├── docs/
│   ├── adr/                 # Architecture Decision Records (runbooks and architecture.md planned)
│   ├── workflows.md         # Design of the Temporal workflow
│   └── api/openapi.yaml     # API contract, written before the code
├── src/netops/
│   ├── domain/              # Entities, value objects, business rules
│   ├── application/         # Use cases, ports
│   ├── infrastructure/      # Adapters: DB, Terraform, NetBox, AWS/GCP
│   ├── api/                 # FastAPI routers, schemas, Problem Details errors
│   │   └── portal/          # Self-service portal: Jinja2 templates, HTMX, session and CSRF
│   ├── workflows/           # Temporal workflow & activities (deterministic orchestration)
│   ├── bootstrap.py         # Composition root: wires adapters into ports
│   ├── worker.py            # Temporal worker entry point
│   └── cli.py               # `netops` administration command
├── tests/{unit,contract,integration,workflows}/
├── infra/terraform/
│   ├── modules/             # Foundation (vpc, security_groups, dns_zone, alb) and changes (firewall_rule, dns_record, lb_backend)
│   └── envs/sandbox/        # Foundation composed for a throw-away AWS sandbox
├── deploy/{helm,argocd}/
├── docker/                  # Config mounted into local containers
│   ├── postgres/init/       # First-start script: databases + dedicated users
│   └── temporal/            # Schema / namespace jobs, dynamic config
├── .github/workflows/
├── alembic.ini              # Database migrations (URL comes from the environment)
├── scripts/                 # bootstrap-backend.sh (Terraform state bucket), seed_netbox.py (demo data)
├── docker-compose.yml       # Local stack: PostgreSQL, Temporal, Temporal UI
├── docker-compose.netbox.yml # Optional NetBox (source of truth), its PostgreSQL and Valkey
└── Makefile                 # Command catalogue (`make help`)
```

---

## Getting started

### Prerequisites

- Linux, macOS or WSL2
- [uv](https://docs.astral.sh/uv/) (manages Python 3.12, the virtualenv and the lockfile)
- Git, Docker
- [Terraform](https://developer.hashicorp.com/terraform/install) 1.14 or later (for `make tf-check`)

### Setup

```bash
git clone https://github.com/SNsitso/NetOps-Self-Service-Platform.git
cd NetOps-Self-Service-Platform
uv sync                          # create .venv and install locked dependencies
uv run pre-commit install        # enable git hooks
cp .env.example .env             # then fill in real values (never commit .env)
```

Every password in `.env` must be set: Compose refuses to start if one is missing.

### Local stack

```bash
make up      # start everything and wait until it is healthy (~20 s)
make ps      # services and status
make help    # every available command
```

| Service | Role | Address (from your machine) |
| --- | --- | --- |
| `postgres` | PostgreSQL 17: `netops` database (app) + `temporal`, `temporal_visibility` (Temporal) | `localhost:5432` |
| `temporal-schema` | One-shot job: creates / upgrades the Temporal schema, then exits | - |
| `temporal` | Temporal server 1.32 (gRPC frontend used by the API and the worker) | `localhost:7233` |
| `temporal-create-namespace` | One-shot job: registers the `default` namespace (7-day retention), then exits | - |
| `temporal-ui` | Temporal Web UI | [`http://localhost:8233`](http://localhost:8233) |

Design choices:

- **Start-up order** is enforced with `depends_on` conditions: `postgres` healthy → schema job completed → `temporal` healthy → namespace job and UI.
- **Least privilege**: one PostgreSQL user per consumer (`netops`, `temporal`), each limited to its own databases; the superuser is for administration only.
- **Idempotent jobs**: schema migration and namespace creation are safe to re-run at every `make up`.
- **Localhost only**: every port is bound to `127.0.0.1`, never exposed to the network.
- **Pinned image versions**, never `latest`.

| Command | Effect |
| --- | --- |
| `make up` / `make down` | Start / stop the stack (data is kept) |
| `make logs` | Follow the logs |
| `make reset` | **Delete all local data** and rebuild from scratch (asks for confirmation) |

### NetBox (optional)

NetBox runs as a separate Compose project, so the main stack never depends on it:

```bash
make netbox-up      # http://localhost:8081, first start: a few minutes of migrations
make netbox-seed    # demo prefixes and hosts matching the sandbox VPC (10.20.0.0/16)
```

Set the `NETBOX_*` secrets in `.env` first (see `.env.example`); the admin API token is
`nbt_<NETBOX_API_KEY>.<NETBOX_API_TOKEN>`. Then point the worker at it with `NETOPS_NETBOX_URL`
and `NETOPS_NETBOX_TOKEN` and restart it. Without `NETOPS_NETBOX_URL`, nothing is checked or
recorded. In a shared environment, give the platform its own NetBox user limited to viewing
prefixes and addresses, changing addresses and adding journal entries.

### Run the API

```bash
make up        # PostgreSQL and Temporal
make run       # apply migrations, then serve the API on http://localhost:8000 (auto-reload)
curl -s localhost:8000/health/ready

KEY=$(uv run netops api-key create --owner alice --role requester)
curl -s localhost:8000/api/v1/change-requests -H "X-API-Key: $KEY"
```

Then open the portal at [`http://localhost:8000/portal`](http://localhost:8000/portal) and sign in
with the key (create an `approver` key too, to review and approve changes; run `make worker` so
changes get planned).

The API reads its database settings from `NETOPS_DB_*` environment variables (or `.env`):
`NETOPS_DB_PASSWORD` is required; host, port, name and user default to the local stack.
`http://localhost:8000/` opens the portal. Swagger UI, ReDoc and `openapi.json` are served
while `NETOPS_API_DOCS` is `true` (the default); production can switch them off with
`NETOPS_API_DOCS=false` (the contract stays in [`docs/api/openapi.yaml`](docs/api/openapi.yaml)).

| Command | Effect |
| --- | --- |
| `make run` | Migrate, then run the API with auto-reload |
| `make worker` | Run the Temporal worker that executes `NetworkChangeWorkflow` (restart it after rotating credentials) |
| `make migrate` | Apply database migrations |
| `make migration m="add x"` | Generate a migration from model changes (review it before committing) |

### Run the worker

```bash
make worker    # in a second terminal: polls the `network-changes` task queue
```

The worker runs the `NetworkChangeWorkflow` and its activities: check NetBox, plan, wait for a
decision, apply, verify, complete, update NetBox. By default a **fake network** stands in for the
cloud (`NETOPS_PROVISIONER=fake`): plans are printed in Terraform's format, so the whole flow can
be followed in the Temporal UI ([`http://localhost:8233`](http://localhost:8233)).
`NETOPS_PROVISIONER=terraform` runs Terraform for real (see [Infrastructure](#infrastructure-terraform)),
and `NETOPS_NETBOX_URL` turns the NetBox checks on. It reads `NETOPS_TEMPORAL_*`
variables (address, namespace, task queue), defaulting to the local stack; the API reads the
same variables to start workflows, plus `NETOPS_TEMPORAL_APPROVAL_TIMEOUT_HOURS` (72 by
default): a planned change that nobody approves in time expires.

```bash
uv run netops change-requests resume   # start the workflows that were missed (idempotent)
```

To watch retries and the automatic rollback, put `[simulate:verify-failure]` (or another marker
listed in [`docs/workflows.md`](docs/workflows.md#simulating-failures)) in a change's justification.

### Quality checks

| Command | Purpose |
| --- | --- |
| `make check` | Everything CI runs: lint + all tests with coverage |
| `make test` | Every test with branch coverage (fails under 95%); see [Testing strategy](#testing-strategy) |
| `make test-unit` / `make test-integration` | Fast tests only (no Docker) / tests against a throw-away PostgreSQL |
| `make lint` | Lint (ruff: pycodestyle, Pyflakes, isort, pyupgrade, bugbear, simplify), format check, strict type check (mypy), architecture rules (import-linter: dependencies point inwards, see [Architecture](#architecture)) |
| `make format` | Auto-fix lint issues and format the code |
| `make tf-check` | Terraform: format check, validate, module tests (simulated AWS, no account needed) |
| `uv run pre-commit run --all-files` | Run every git hook on the whole repository |

### Git hooks

Every `git commit` runs, on staged files:

- file hygiene (trailing whitespace, end of file, YAML/TOML syntax, large files, merge conflicts, private keys);
- **gitleaks** secret scanning - a commit containing an AWS key or token is rejected;
- **ruff** lint + format;
- **mypy** strict type checking.

---

## Testing strategy

| Level | Location | What it proves | Speed |
| --- | --- | --- | --- |
| Domain | `tests/unit/domain/` | Lifecycle, value objects and every policy rule, with no I/O (TDD) | milliseconds |
| Use cases | `tests/unit/application/` | Roles, four-eyes principle, policy screening, API keys, with in-memory adapters | milliseconds |
| HTTP | `tests/unit/api/` | Status codes, Problem Details, validation, authentication, with in-memory adapters | milliseconds |
| Portal | `tests/unit/api/test_portal*.py` | Sign-in, cookie attributes, CSRF, security headers, escaping, every page and decision through the real FastAPI app | milliseconds |
| Workflows | `tests/workflows/` | `NetworkChangeWorkflow` on Temporal's time-skipping test server: every path (approval, expiry, retries, rollback) with stand-in activities and with the real use cases; **replay** of recorded histories to catch non-deterministic changes; survival of a worker loss | milliseconds |
| API to workflow | `tests/workflows/test_api_to_workflow.py` | An HTTP request goes through the real Temporal client adapter, a worker and the real activities, until the change is completed on the (fake) network | seconds |
| Terraform | `infra/terraform/modules/*/tests/` | Each module builds what is asked and refuses malformed input, against a simulated AWS provider | seconds |
| NetBox | `tests/unit/application/test_inventory_guard.py`, `tests/unit/infrastructure/test_netbox_inventory.py` | Every `INV-xxx` rule and what is written back; the adapter against a scripted NetBox API (filters, idempotent writes, v2 tokens, error sorting) | milliseconds |
| NetBox, live | `tests/integration/test_netbox_inventory.py` | Opt-in (`NETOPS_NETBOX_TEST_URL`): the adapter against a real NetBox, in a documentation-only network it cleans up | seconds |
| Terraform runner | `tests/unit/infrastructure/test_terraform_provisioner.py`, `tests/integration/test_terraform_workspace.py` | Plan, apply, verify and rollback against a scripted Terraform (fingerprints, idempotent retries, error sorting, no secret leaked to the subprocess); the generated workspace is validated by the real `terraform` binary | seconds |
| Contract | `tests/contract/` | `openapi.yaml` is valid, consistent with the domain, and identical to what the API serves | milliseconds |
| Integration | `tests/integration/` | Real PostgreSQL 17 started by [testcontainers](https://testcontainers.com/): migrations, SQL, optimistic locking, the unique index behind `CHG-001`, the full HTTP stack wired like production | seconds |

`make test` runs everything with branch coverage (the build fails under 95%); `make test-unit`
skips the tests that need Docker. Integration tests start their own database: nothing to set up,
no shared state with the local stack.

---

## Continuous integration

Every pull request (and every push to `main`) runs [`.github/workflows/ci.yml`](.github/workflows/ci.yml) on GitHub Actions. The jobs run in parallel:

| Job | What it does |
| --- | --- |
| **Lint, type-check and tests** | `uv sync --locked` (fails if `uv.lock` is out of date), then `make check`: the exact command developers run locally, including the integration tests against a throw-away PostgreSQL (Docker is available on the runner) and the generated Terraform workspaces (Terraform is installed in the job) |
| **Terraform format, validate and tests** | `make tf-check`: `terraform fmt`, `validate` of every module and environment, and the module tests against a simulated AWS provider. No cloud credentials in CI |
| **Secret scanning (full git history)** | gitleaks on **every commit**, not only the latest one: a secret committed then deleted is still caught |

Supply-chain and security hardening:

- Third-party actions are **pinned to a full commit SHA** (immutable), kept up to date by **Dependabot**, which also tracks Python dependencies, container images and pre-commit hooks.
- The `GITHUB_TOKEN` is **read-only** (`permissions: contents: read`) and is not persisted in the checkout.
- Runner image, uv and gitleaks versions are pinned; a new push cancels the outdated run of the same branch.

`main` is protected by a repository ruleset: changes land **only through a pull request**, both checks must pass on a branch that is **up to date** with `main`, and force pushes and branch deletion are blocked.

---

## Security principles

- No secrets in the repository; credentials come from environment variables only (`.env.example` provided, `.env` ignored).
- Least-privilege IAM for every component.
- Strict input validation at the API boundary and in the domain.
- Every change requires an explicit human approval, by someone other than the requester (four-eyes principle), and is fully audited.
- Personal, revocable API keys; only SHA-256 digests are stored, compared in constant time.
- Unknown fields in requests are refused (no mass assignment); identity always comes from the key.
- Portal: hardened session cookie, CSRF tokens, autoescaping, strict Content Security Policy, no third-party scripts ([ADR-0007](docs/adr/0007-portal-sessions-with-api-key-cookie.md)).
- Secret scanning on every commit (pre-commit) and on the full git history (CI).
- CI actions pinned to commit SHAs; least-privilege `GITHUB_TOKEN`; protected `main` branch.
- Planned: checkov, tflint and Trivy scans in CI.
