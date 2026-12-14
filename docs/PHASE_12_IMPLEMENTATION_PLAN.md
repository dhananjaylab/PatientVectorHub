# Phase 12 Implementation Plan — Production Deployment (living status tracker)

Same pattern as `docs/PHASE_11_IMPLEMENTATION_PLAN.md`: this table is
kept current as stages land, not written once at the end. See
`docs/adr/ADR-019-...md` for why each foundational decision came out
the way it did.

## Confirmed decisions (this session)

1. EKS applies for review windows, `terraform destroy` after — not an
   always-on cluster.
2. Vault stays self-hosted (BUSL), gains AWS KMS auto-unseal — zero
   changes to existing `vault_client.py` code.
3. Weaviate + Qdrant move to Weaviate Cloud + Qdrant Cloud — no
   self-hosted StatefulSets, `dual_write_store.py` unchanged.

## Stage status

| Stage | Scope | Status |
|---|---|---|
| 12.0 | Prep: reconstruct `Makefile` + `.pre-commit-config.yaml`, pin `trivy-action` by SHA | ✅ Implemented this session |
| 12.1 | Terraform: bootstrap (state bucket, ECR, GitHub OIDC deploy role) + cluster (VPC, EKS Auto Mode, Vault IRSA role; Pod Identity replaced by IRSA, see ADR-022 addendum) | ✅ Implemented this session |
| 12.2 | Helm chart (`Chart.yaml` + `templates/`) for api-gateway, celery-worker, celery-beat, kafka-consumer; templated NetworkPolicies | ✅ Implemented (ADR-020) |
| 12.3 | Ingress + TLS | ✅ Implemented (ADR-021): EKS Auto Mode ALB, HTTP-only, no domain |
| 12.4 | Vault Helm release with `seal "awskms"`, bootstrap Job, policy, periodic app token | ✅ Implemented (ADR-022). Kubernetes auth method deliberately NOT used (periodic token, no app change). Ephemeral Vault, blocked for real PHI by a render-time guard |
| 12.5 | Weaviate Cloud / Qdrant Cloud connection secrets, Keycloak persistence (point KC_DB at Aiven Postgres so realm/user data survives cluster teardown) | ✅ Implemented (ADR-023): Keycloak 26.8.2 Deployment, separate `keycloak` DB on Aiven, cluster-internal only; Qdrant schema Job (off by default); preflight guard; CI secrets via values file |
| 12.6 | KEDA install + `ScaledObject` for celery-worker | ✅ Implemented (ADR-024). Scales on the Redis `doc-ingest` queue length, NOT `pvh_kafka_consumer_lag` (deliberate deviation, see ADR); kafka-consumer fixed; min 1 / max 6; per-replica target 8 is a placeholder (no per-worker throughput was ever measured) |
| 12.7 | Aiven production connectivity + NetworkPolicy egress reconciliation; `dr_switch_to_qdrant.sh` retired (ADR-025) | ✅ Implemented (ADR-025; chart verified only with the local render harness, not real Helm) |
| 12.8 | CI/CD: Terraform plan/apply gates in GitHub Actions, image promotion flow, GitHub Environment protection rules | ✅ Implemented (ADR-026): manual deploy gated on green CI, build-once promote-by-SHA, terraform.yml (PR plan, manual apply/destroy), four OIDC roles. No workflow has run on a real runner yet |
| 12.9 | Go-live checklist + runbooks | ✅ Implemented (ADR-027): `docs/GO_LIVE_CHECKLIST.md` (review-window items + 10 real-PHI gates, all unmet), six runbooks, `scripts/golive_check.py` + `make golive-check*`, post-deploy smoke test. Nothing run on a real cluster yet; real PHI NOT allowed |

## What's verified vs. not, for Stages 12.0–12.1

Verified by actually running things this session:
- Every new `.tf` file parses as valid HCL (`infra/terraform/tests/test_terraform_structure.py`, 36 tests, all passing)
- The specific security/cost properties the design depends on are
  present in the actual files (state bucket hardening, ECR scan-on-push,
  OIDC trust-policy scoping, no wildcard IAM actions, S3 native locking
  not DynamoDB, IRSA namespace matching the real NetworkPolicies,
  EKS Auto Mode enabled, no always-on defaults) — same test file
- Every `Makefile` target dry-runs cleanly (`make -n <target>`, all 29 targets)
- `.pre-commit-config.yaml` YAML parses; every hook `rev:` is a commit
  SHA verified via `git ls-remote --tags` against the real hook repo,
  not copied from an example (one guessed SHA was caught and corrected
  during this same review — shellcheck-py's actual latest tag is
  v0.9.0.6, not the v0.10.0.1 first written)
- The `trivy-action` pin SHA (`57a97c7e...`) matches the specific
  release named as safe across multiple independent advisories for
  CVE-2026-33634

Not verified, and can't be from this sandbox (no network path to
`registry.terraform.io` or AWS):
- `terraform init` / `validate` / `plan` against the real providers
- `helm lint` (chart doesn't exist yet — Stage 12.2)
- Whether the `terraform-aws-modules/eks` v21 `access_entries` map
  shape in `eks.tf` is byte-for-byte correct — checked against the
  module's documented schema, not against the module itself

Run `terraform init && terraform validate` in both `bootstrap/` and
`cluster/` before the first real `apply` — that's the verification
step this session genuinely could not do.
