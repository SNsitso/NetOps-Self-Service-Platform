# ADR-0003: Server-rendered self-service portal with FastAPI, Jinja2 and HTMX

- **Status:** Accepted
- **Date:** 2026-12-05
- **Deciders:** Serge Sitsofe

## Context and problem

The platform is API-first: every capability is exposed through a documented REST API, and
FastAPI generates an interactive Swagger UI for it.

The people who request network changes, however, are not all developers. A project manager who
needs a DNS record, or an approver who must review a Terraform plan before saying yes, will not
craft JSON payloads in Swagger. Without a proper interface they fall back to tickets and chat
messages, which is exactly the slow, untraceable process the platform is meant to replace.

The interface needs to:

- let a requester submit a change with a guided form and follow its status live;
- let an approver read the planned change (the Terraform plan diff) and approve or reject it;
- reuse the business rules and use cases instead of duplicating them;
- stay within the project's skills and stack (Python backend, no separate front-end toolchain).

**Which user interface do we offer to non-technical requesters and approvers?**

## Considered options

1. **Swagger UI only**: no dedicated interface; requesters use the generated API documentation.
2. **Server-rendered portal with FastAPI, Jinja2 and HTMX**: HTML pages rendered by the backend;
   HTMX attributes (`hx-post`, `hx-get`, `hx-trigger`) send requests and swap page fragments,
   for example to refresh the status of a change, without writing JavaScript.
3. **Single-page application (React or similar)** calling the REST API.

## Decision

We choose **option 2: a server-rendered portal with FastAPI, Jinja2 and HTMX** (roadmap step 2.7),
in addition to the REST API and Swagger UI, which remain the interface for scripts and developers.

The portal is **one more driving adapter** in the hexagonal architecture
([ADR-0001](0001-ddd-hexagonal-architecture.md)): its routes live in `api/`, call the same use
cases as the REST endpoints and never contain business rules. Three screens are planned:

- **New request**: a guided form per change type (firewall rule, DNS record, load balancer
  backend), validated by the same domain rules as the API.
- **My requests**: the status of each change, refreshed live through HTMX polling.
- **Approvals**: the pending changes with their Terraform plan diff, and approve / reject
  actions restricted to the approver role.

Option 1 was rejected because it does not serve non-technical users and makes the demo
unconvincing. Option 3 was rejected because it adds a second codebase, a JavaScript build
toolchain and a second deployment for three simple screens, and falls outside the skills the
project targets.

## Consequences

### Positive

- **Usable by non-technical employees**, which is the condition for the self-service promise.
- **No duplicated logic**: the portal and the API share the same use cases and validation.
- **One language, one deployment**: templates ship with the API image; no Node.js toolchain,
  no CORS, no separate front-end pipeline.
- **Demonstrates the architecture**: two adapters (REST API and portal) on the same core.

### Negative

- **Less rich interactivity** than a single-page application; complex client-side behaviour
  would be awkward with HTMX.
- **Two interfaces to maintain** (REST API and portal) and to test.
- **Browser security becomes our concern**: authenticated sessions or cookies, CSRF protection on
  forms, output escaping in templates (Jinja2 autoescaping must stay on).

### Mitigations

- Keep the portal deliberately small (three screens); if richer needs appear, a new ADR can
  supersede this one with a single-page application on top of the same API.
- Portal routes are thin and covered by integration tests; business behaviour is tested once,
  in the domain and application layers.
- CSRF tokens on every form, autoescaping enabled, and the same role checks as the API (step 1.6).

## References

- HTMX documentation: <https://htmx.org/docs/>
- [ADR-0001](0001-ddd-hexagonal-architecture.md): the portal is a driving adapter in `api/`.
- README, [Graphical interfaces](../../README.md#graphical-interfaces).
