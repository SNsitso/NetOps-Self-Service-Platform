# ADR-0007: Portal sign-in with the personal API key in a hardened cookie

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

The self-service portal ([ADR-0003](0003-self-service-portal-htmx-jinja2.md)) is used from a
browser. The REST API authenticates every call with a personal API key sent in the `X-API-Key`
header ([ADR-0005](0005-personal-api-keys-with-roles.md)), but a browser does not add a custom
header to page loads and form submissions: the portal needs a session.

Requirements:

- the same identities and roles as the API, with no second account system;
- revoking a key must lock its owner out of the portal **at once**, as it does for the API;
- no secret readable by page scripts, and no cross-site request forgery (CSRF): a page on
  another site must not be able to approve a change in the name of a signed-in approver;
- nothing more to operate in the local and sandbox environments (no session store, no new
  secret to provision).

**How does a person sign in to the portal, and how is the session kept?**

## Considered options

1. **Server-side sessions**: sign in with the API key, store a random session id in a cookie
   and the session in PostgreSQL or Redis.
2. **Signed session cookie** (Starlette `SessionMiddleware`): sign in with the API key, keep the
   person's name and roles in a cookie signed with a server secret.
3. **The API key itself in a hardened cookie**: sign in with the API key, keep it in an
   `HttpOnly`, `Secure`, `SameSite=Strict` cookie, and authenticate it on every request exactly
   like the `X-API-Key` header.
4. **OIDC single sign-on** with a corporate identity provider.

## Decision

We choose **option 3**, until single sign-on arrives (option 4, which would supersede this
ADR together with ADR-0005).

- The cookie is named `__Host-netops-session`: the `__Host-` prefix makes browsers refuse it
  unless it is `Secure`, has `Path=/` and no `Domain`, so a sibling subdomain cannot set or
  overwrite it. It is `HttpOnly` (unreadable by scripts) and `SameSite=Strict` (never sent with
  a request started from another site), and expires after 8 hours.
- Every portal request authenticates the cookie with the same `Authenticator` port as the API:
  a revoked key fails immediately.
- Every state-changing request carries a **CSRF token**: an HMAC-SHA256 of a fixed label keyed
  with the person's API key. Only someone who knows the key can compute it, and it is checked in
  constant time. The sign-in form, which has no session yet, uses a double-submit token (a random
  value in a `SameSite=Strict` cookie and in the form) against login CSRF.
- Portal pages are sent with a strict Content Security Policy (`default-src 'self'`, no inline
  script, `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`, `Referrer-Policy` and
  `Cache-Control: no-store`. HTMX is served by the API itself, pinned and verified against the
  npm registry checksum, so there is no third-party script origin.

Option 1 was rejected because it adds a session table or a Redis service, and its revocation
must be wired to key revocation. Option 2 was rejected because a signed cookie stays valid
after its key is revoked, until it expires, and it needs a signing secret to provision and
rotate. Option 4 is the target for a real company but needs an identity provider that the local
and sandbox environments do not have.

## Consequences

### Positive

- **One identity system** for the API and the portal; revocation is immediate everywhere.
- **Nothing to operate**: no session store, no signing secret.
- **Defence in depth against CSRF**: `SameSite=Strict` and a token, either of which is enough.

### Negative

- **The long-lived credential travels with every portal request**, instead of a short-lived
  session id. It never leaves TLS in production and is not readable by scripts, but a stolen
  cookie is a stolen key (valid until revoked, not only for 8 hours).
- **Signing out does not revoke the key**: it only deletes the cookie from that browser.
- People must paste an API key to sign in, which is acceptable for an internal tool but not a
  polished experience.

### Mitigations

- TLS everywhere outside the developer's machine (step 4.2, ingress); browsers treat
  `localhost` as a secure context, so `Secure` cookies work locally.
- Keys are personal and revocable in one command (`netops api-key revoke`).
- Moving to OIDC (option 4) replaces the sign-in step only: the portal routes depend on the
  `Authenticator` port, not on how the credential was obtained.

## References

- [ADR-0003](0003-self-service-portal-htmx-jinja2.md), [ADR-0005](0005-personal-api-keys-with-roles.md)
- OWASP Cross-Site Request Forgery Prevention Cheat Sheet (synchronizer token, signed double-submit cookie, login CSRF)
- MDN, cookie prefixes (`__Host-`) and `SameSite`
