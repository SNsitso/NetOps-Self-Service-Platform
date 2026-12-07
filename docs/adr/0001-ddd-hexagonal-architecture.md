# ADR-0001: Domain-Driven Design with a hexagonal architecture

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

The platform lets employees request network changes (firewall rules, DNS records, load balancer
backends) through self-service, and applies them safely: validation, Terraform plan, human
approval, apply, verification, automatic rollback, notification.

Two very different kinds of code live in the same codebase:

- **Business rules that must never be wrong.** A rule opening SSH to `0.0.0.0/0`, a forbidden
  CIDR, a sensitive port or a conflicting DNS record must be rejected every time. A bug here is a
  security incident, not a cosmetic issue. These rules change when the security policy changes.
- **Technical integrations that will change.** The platform talks to a REST API (FastAPI), a
  self-service portal (HTMX), a database (PostgreSQL), a workflow engine (Temporal), an
  infrastructure tool (Terraform), two clouds (AWS, then GCP) and a source of truth (NetBox).
  Each of them can be upgraded, replaced or mocked, and each one is slow or impossible to run in
  a unit test.

If the business rules are written inside FastAPI routes, SQLAlchemy models or Terraform
activities, three problems appear:

1. **The rules cannot be tested in isolation**: every test needs a database, an HTTP client or
   a Temporal worker, so tests are slow and few.
2. **The rules get duplicated**: the API, the portal and the workflow each re-implement "is this
   change allowed?", and the copies drift apart.
3. **Every technology change touches the business rules**: adding GCP next to AWS, or replacing
   the database, means editing code that decides what is safe.

**How do we structure the code so that the business rules are written once, tested fast and in
isolation, and protected from technology changes?**

## Considered options

1. **Layered by technical concern**: `routes/`, `services/`, `models/`. Services hold the logic
   and import SQLAlchemy, Temporal and Terraform helpers directly.
2. **Domain-Driven Design with a hexagonal architecture (ports and adapters)**: a pure domain at
   the centre, use cases and ports around it, adapters for every technology at the edge.
3. **Full Clean Architecture**: the same dependency rule with more explicit layers (entities,
   use cases, interface adapters, frameworks), request/response models for every use case.

## Decision

We choose **option 2: Domain-Driven Design with a hexagonal architecture**.

The code is organised in five packages under `src/netops/`, with one rule: **dependencies point
inwards, towards the domain**.

```text
        api/  (FastAPI, HTMX portal)          workflows/  (Temporal)
                     \                            /
                      v                          v
                 application/  (use cases + ports = interfaces)
                      |                          ^
                      v                          | implements
                  domain/                  infrastructure/
    (entities, value objects, rules)   (PostgreSQL, Terraform, NetBox, AWS, GCP)
```

| Package | Contains | May import |
| --- | --- | --- |
| `domain/` | Entities (`ChangeRequest`), value objects (`Cidr`, `Port`, `FirewallRule`...), business rules, domain errors | The Python standard library only |
| `application/` | Use cases (submit, approve, apply a change) and **ports**: `Protocol` interfaces such as `ChangeRequestRepository` or `TerraformRunner` | `domain/` |
| `infrastructure/` | **Adapters** implementing the ports: SQLAlchemy repositories, Terraform runner, NetBox client, AWS and GCP providers | `application/`, `domain/`, third-party libraries |
| `api/` | FastAPI routers, Pydantic schemas, authentication, portal templates | `application/`, `domain/` |
| `workflows/` | Temporal workflows and activities, which call the use cases | `application/`, `domain/` |

Adapters are plugged into ports in one place per process, the **composition root**: the API
application factory and the Temporal worker entry point. They are the only modules allowed to
import `infrastructure/`; everything else receives its dependencies (dependency injection).

The domain is split by bounded context (`change_request`, `firewall`, `dns`, `load_balancer`),
each with its own vocabulary, mirroring how network teams already think about changes.

Option 1 was rejected because it produces exactly the three problems described above. Option 3
was rejected as too much ceremony for a team of one: option 2 gives the same protection of the
business rules with fewer layers.

## Consequences

### Positive

- **Business rules are written once** and reused by the API, the portal and the workflows.
- **Fast, isolated tests**: the domain is tested with plain `pytest`, in milliseconds, without a
  database, Docker or network. This makes test-driven development practical for the rules that
  matter most.
- **Technology is replaceable**: adding GCP next to AWS means writing a new adapter for an
  existing port; the business rules do not change. The same goes for swapping a database or
  mocking Terraform in tests (an in-memory adapter).
- **Clear places for code**: a reviewer knows where a rule, a SQL query or an HTTP route belongs.

### Negative

- **Model duplication**: one concept exists as a domain entity, a SQLAlchemy model and a Pydantic
  schema. Adding a field touches four to five files (domain, ORM model, Alembic migration, API
  schema, mappers), and a mapper that forgets a field is a bug.
  This duplication is partly intended: the three models change for different reasons (the API
  schema is a public, versioned contract; the table follows storage constraints; the entity
  follows business rules), so a database migration cannot silently break the API contract.
- **More code and indirection** than a simple CRUD application: ports, adapters and mappers must
  be written before anything works end to end.
- **Learning curve**: a newcomer has to learn the dependency rule and where each piece goes.
- **The rule relies on discipline** unless it is checked automatically.

### Mitigations

- Mappers are explicit, small and covered by tests; integration tests do a full round trip
  (API, database, API) to catch a forgotten field.
- The dependency rule will be enforced in CI with an import checker (for example
  `import-linter`), so a forbidden import fails the pipeline instead of relying on code review.
- This ADR and the package layout in the README document where code goes.

## References

- Alistair Cockburn, *Hexagonal Architecture* (ports and adapters), 2005.
- Eric Evans, *Domain-Driven Design*, 2003.
- Repository layout: [`README.md`](../../README.md#repository-layout).
