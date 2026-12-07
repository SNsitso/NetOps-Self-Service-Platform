# ADR-0009: Foundation modules owned by the platform, one small module per kind of change

- **Status:** Accepted, amended by [ADR-0010](0010-terraform-runs-in-isolated-workspaces.md) (state granularity)
- **Date:** 2026-12-07
- **Deciders:** Serge Sitsofe

## Context and problem

The platform applies change requests to a network: a firewall rule in a security group, a DNS
record in a zone, a backend in a load balancer target group. The containers of those changes
(the VPC, the security groups, the zone, the load balancer) must exist first, and they change
rarely.

If one Terraform configuration held both the containers and every requested change:

- each change request would plan and apply the whole network, slowly, with a large blast radius;
- two change requests could not run at the same time (one state, one lock);
- an inline rule list in a security group would delete rules added by other requests;
- rolling back one change would mean editing a shared file.

**How is the Terraform code split between what the platform team builds and what change
requests modify?**

## Considered options

1. **One configuration** holding the network and a list of every requested change.
2. **Foundation + one module per kind of change**: the foundation (VPC, security groups, DNS
   zone, load balancer and target groups) is applied by the platform team; each change request
   is applied alone, with its own state, by a small module (`firewall_rule`, `dns_record`,
   `lb_backend`) that receives the IDs of the foundation resources.
3. **No Terraform for changes**: the worker calls the AWS API directly.

## Decision

We choose **option 2**.

- `infra/terraform/modules/{vpc,security_groups,dns_zone,alb}`: the foundation, composed per
  environment in `infra/terraform/envs/<env>`, whose outputs (security group IDs, zone ID,
  target group ARNs) are what change requests refer to.
- `infra/terraform/modules/{firewall_rule,dns_record,lb_backend}`: one change each. Security
  groups have **no inline rules**, so rules owned by change requests are never overwritten.
- One state per change request (step 3.2): a change is planned, applied and destroyed
  (rolled back) on its own, and independent changes run in parallel.
- Change modules validate their inputs with the same rules as the domain: a malformed request
  that escaped the platform is still refused before reaching AWS.

Option 1 was rejected for the blast radius, the shared lock and the rollback difficulty.
Option 3 was rejected because the platform would lose the plan shown to approvers, drift
detection, and idempotent applies that Terraform gives for free.

## Consequences

### Positive

- Small, fast plans that approvers can read; independent changes in parallel.
- Rollback of one change is `terraform destroy` of its own state.
- The foundation can be reviewed and changed through normal pull requests.

### Negative

- Many small states to store and clean up.
- Foundation outputs become a contract: renaming a security group in the foundation breaks the
  change requests that refer to it.

### Mitigations

- States live in one S3 bucket with a key per change request (step 3.2); finished changes keep
  their state for audit and rollback.
- Foundation names come from variables and are validated like the domain names.

## References

- [ADR-0001](0001-ddd-hexagonal-architecture.md): the Terraform runner is a driven adapter.
- [ADR-0008](0008-terraform-tested-without-a-cloud-emulator.md): how these modules are tested.
