# ADR-0010: Each change runs in an isolated Terraform workspace with one state per managed resource

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

The workflow must plan, apply, verify and roll back a change with Terraform
([ADR-0009](0009-foundation-and-change-terraform-modules.md)). The worker runs Terraform as a
subprocess, unattended, with cloud credentials, on values typed by an employee. Several forces
are in tension:

- **Injection**: values from a request must never become Terraform code.
- **Concurrency**: two approved changes must be able to run at the same time without sharing a
  directory, a plan file or a lock.
- **Lifecycle of a resource**: a DNS record created by one request is deleted by another request
  weeks later. ADR-0009 planned one state per change request; the deletion would then have no
  state that knows the record.
- **What was approved is what is applied**: the approver reads a plan. If the network drifts
  between that plan and the apply (hours later), the apply must not silently do something else.
- **Locking** of remote states without extra infrastructure to pay for and clean up.

How does the worker turn a change request into a safe, repeatable Terraform run?

## Considered options

1. **Shared working directory and one state per change request** (ADR-0009 as written).
2. **Generated HCL from templates**, one directory per change, state per change request.
3. **Isolated JSON workspace per run, values in a tfvars file, one state per managed resource,
   S3 backend with native locking, plan fingerprint checked at apply.**

## Decision

Option 3.

- **Workspace**: every Terraform run gets a fresh temporary directory holding `main.tf.json`
  (provider, backend, foundation lookup, one call to the change module) and
  `terraform.tfvars.json` (the request values). It is deleted after the run. The configuration
  is built as JSON data, never by string templating, and request values only reach Terraform
  as variables: a value containing `${...}` stays a literal string. The provider lock file of
  the environment is copied in, so every run uses reviewed provider versions and checksums.
- **State key** = `changes/<kind>/<sha256 of the resource key>.tfstate`. The resource key
  (`sg:proto:ports:cidr`, `zone:name:type`, `target group:ip:port`) is the same for the request
  that creates a resource and the one that deletes it. This amends ADR-0009 (state granularity).
- **Backend**: one S3 bucket per account and region, created by `scripts/bootstrap-backend.sh`
  (versioning, encryption, public access blocked, TLS only), with `use_lockfile = true`: Terraform
  1.10+ locks with a conditional write in S3, no DynamoDB table. Without a bucket, states are
  local files for development.
- **Foundation lookup**: the workspace reads the foundation outputs with
  `terraform_remote_state` and maps a name (security group, zone, target group) to its ID. A
  postcondition refuses a name the platform does not manage, before anything is planned.
- **Plan fingerprint**: the plan returned to the approver ends with the SHA-256 of its resource
  changes. At apply, the worker plans again and compares: a different fingerprint fails the
  change ("the network changed since the plan was approved"); no change at all means an
  earlier attempt already applied it (idempotent retry).
- **Errors**: timeouts, throttling and network errors are transient (Temporal retries them);
  invalid input, missing permissions and expired credentials are permanent, with a message
  telling the operator to refresh credentials and restart the worker.
- **Environment**: the subprocess only receives `PATH`, `HOME`, proxies, `AWS_*` and `TF_*`;
  platform secrets (`NETOPS_*`, database passwords) never reach it.

Option 1 was rejected: a shared directory serialises every change and the deletion problem
remains. Option 2 was rejected: templating HCL with user values is an injection risk and
generated HCL is harder to validate than JSON.

## Consequences

### Positive

- Changes run in parallel; each one locks only the state of the resource it touches.
- Creation, deletion and rollback of a resource share one state: a deletion knows exactly what
  to destroy, a rollback is a destroy (or a re-create) of that state.
- No injection path from a request into Terraform code.
- The apply cannot diverge from the approved plan without failing loudly.

### Negative

- Every run initialises a fresh workspace (a few seconds, even with the plugin cache).
- Many small state files; a resource deleted outside the platform leaves a stale state.
- The apply plans a second time to compare fingerprints (one more call to AWS).

### Mitigations

- `TF_PLUGIN_CACHE_DIR` shares provider binaries between runs.
- States are versioned in S3 and named after the resource; `make sandbox-down` deletes them all.
- Verification after apply is a third plan that must show no change (step 3.4 adds real checks).

## References

- [ADR-0008](0008-terraform-tested-without-a-cloud-emulator.md), [ADR-0009](0009-foundation-and-change-terraform-modules.md)
- Terraform S3 backend, `use_lockfile`: https://developer.hashicorp.com/terraform/language/backend/s3
- Terraform JSON configuration syntax: https://developer.hashicorp.com/terraform/language/syntax/json
- `terraform plan -detailed-exitcode`: https://developer.hashicorp.com/terraform/cli/commands/plan
