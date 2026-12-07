# ADR-0005: Personal API keys with roles, stored as SHA-256 digests

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

Every change request must record **who** asked for it and **who** approved it: the audit
trail and the four-eyes principle depend on a trustworthy identity. Two roles are needed:
`requester` (submit and cancel their own changes) and `approver` (approve, reject or cancel
any change).

The callers are people using the API from scripts or CI jobs today, and through the
self-service portal later. There is no identity provider available in the local and sandbox
environments, and the platform must work there too.

Credentials must never be stored in a form that would let a database leak become an
account takeover, and a compromised credential must be revocable at once.

How do callers authenticate, and how are their credentials stored?

## Considered options

1. **OIDC / JWT from a corporate identity provider** (Keycloak, Entra ID, Okta).
2. **Self-issued JWT** signed by the platform (login endpoint + password).
3. **Personal API keys** issued by an administrator, stored as hashes, sent in a header.

## Decision

Option 3 for now, behind the `Authenticator` port so that option 1 can be added later
without touching the use cases.

- A key is `nsp_<key_id>_<secret>`: a 12-character public id used to look the key up, and
  a 256-bit random secret (`secrets.token_urlsafe(32)`). The prefix makes leaked keys easy
  to recognise in logs and by secret scanners.
- Only the **SHA-256 digest** of the secret is stored, and digests are compared in constant
  time (`hmac.compare_digest`). A slow password hash (bcrypt, Argon2) is not needed: it
  protects low-entropy passwords against guessing, whereas a 256-bit random secret cannot be
  guessed, and a fast hash keeps every request cheap.
- Each key belongs to one person and carries their roles. The requester of a change is
  always the owner of the key, never a field of the request body.
- Keys are issued, listed and revoked with the `netops api-key` command. The secret is
  printed once, on standard output only. Revocation takes effect on the next request.
- Keys are sent in the `X-API-Key` header, over HTTPS outside the local machine.

Option 1 is the target for a real company deployment (single sign-on, central offboarding),
but needs an identity provider in every environment, which the sandbox cannot guarantee.
Option 2 would make the platform manage passwords and token signing keys: more attack
surface for no benefit over option 3 at this stage.

## Consequences

### Positive

- Simple to use from scripts and CI (`curl -H "X-API-Key: ..."`), and to test.
- A database leak does not reveal usable keys.
- Instant revocation, per person.
- The `Authenticator` port keeps the door open to OIDC.

### Negative

- Keys do not expire on their own and can be leaked by careless users (shell history,
  committed `.env` files).
- No single sign-on: leaving the company does not revoke keys automatically.
- Each request reads the key from the database.

### Mitigations

- gitleaks runs in pre-commit and CI; the `nsp_` prefix makes keys easy to detect.
- Keys are listed with their owner and creation date so they can be reviewed and revoked.
- An expiry date and OIDC support can be added behind the same port; a later ADR will
  supersede this one when the platform is deployed in a company with an identity provider.
- The lookup is by primary key: cheap. A short in-memory cache can be added if needed.

## References

- [OWASP API Security Top 10: API2 Broken Authentication](https://owasp.org/API-Security/editions/2023/en/0xa2-broken-authentication/)
- [Python `secrets` module](https://docs.python.org/3/library/secrets.html)
- [ADR-0001](0001-ddd-hexagonal-architecture.md), [ADR-0004](0004-api-first-openapi-contract.md)
