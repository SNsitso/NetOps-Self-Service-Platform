# ADR-0008: Terraform is tested with simulated providers; real applies only in a sandbox

- **Status:** Accepted
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

Phase 3 writes the Terraform that the platform applies to AWS (and later GCP). This code must
be tested on every pull request, like the Python code, but:

- a real AWS account costs money and is not available yet; a sandbox (temporary training
  account) will be used later, and it expires after a few hours;
- LocalStack, the usual AWS emulator, has required an account and an auth token since its
  2026.03 release; its free plan is limited to non-commercial use, and older token-free images
  are no longer maintained and do not emulate every service (load balancers);
- CI must not hold cloud credentials for a validation that does not need them.

**How do we test the Terraform code before a cloud account is available, and in CI?**

## Considered options

1. **LocalStack** (current image with a free account token, or an old pinned image).
2. **Another emulator** (Floci, LocalEmu...).
3. **Simulated providers**: `terraform validate` plus `terraform test` with `mock_provider`
   (Terraform 1.7+), then real applies in a sandbox when one is available.
4. **Real AWS in CI** on a dedicated account.

## Decision

We choose **option 3**.

- Every module has `tests/*.tftest.hcl` run with a simulated AWS provider: no account, no
  credentials, no cost, a few seconds per module. They check what our code decides (names,
  ranges, ports, protocols, which resource is created) and that malformed inputs are refused.
- `make tf-check` (format, validate, tests) runs locally and in CI.
- Real `plan`/`apply` happen in a sandbox, by hand at first, then with `make sandbox-up` /
  `make sandbox-down`. Everything a sandbox may restrict (region, zones, names) is a variable.

Option 1 was rejected because it needs an account and a secret in CI for a partial emulation,
or an unmaintained image. Option 2 was rejected because young emulators may behave differently
from AWS, which would give false confidence. Option 4 was rejected for cost and because CI
would hold cloud credentials.

## Consequences

### Positive

- Fast, free and secret-free tests on every pull request.
- The same modules run unchanged in any sandbox or account.

### Negative

- **A simulated provider does not know AWS**: it does not catch an API refusal (quota, invalid
  combination, missing permission) or a wrong assumption about AWS behaviour. Those only show
  up in a real apply.
- Computed attributes are random in tests; assertions can only check what our code sets.

### Mitigations

- A real apply in a sandbox before calling a Terraform step done in production terms, and a
  post-change verification on the real network (step 3.4).
- Module inputs are validated like the domain, so most mistakes are refused before AWS sees them.
- Static analysis (tflint, checkov) arrives in step 3.6.

## References

- Terraform tests and mocks: <https://developer.hashicorp.com/terraform/language/tests/mocking>
- LocalStack 2026.03.0 release notes: <https://blog.localstack.cloud/localstack-for-aws-release-2026-03-0/>
