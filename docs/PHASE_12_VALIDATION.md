# Phase 12 validation (all stages 12.0–12.9)

Validated 2026-12-09 against the repository dump uploaded that day. "Verified" below means executed here; everything else is stated as unverified.

## Evidence

| Check | Tool | Result |
|---|---|---|
| Chart + Terraform + workflow + go-live tests | `pytest infra/helm/tests infra/terraform/tests` | all pass; 3 skips (patch file absent; two checks that need a git history containing `certs/`) |
| Workflow syntax, expressions, action inputs | `actionlint` 1.7.12 (+ shellcheck) | `deploy.yml` and `terraform.yml` clean after quoting fixes; `ci.yml` has pre-existing shell errors (below) |
| Chart rendering | local Go harness (approximates Helm) | dev/staging/prod render, also with Kafka TLS + FQDN egress |
| Image names | chart vs `bootstrap/ecr.tf` | `pvh-api`, `pvh-workers` agree |
| Region settings | new `test_region_consistency.py` | caught a real split (below), passes after fix |
| `terraform fmt` | **you ran it for real**; your tree differs from mine only in alignment | my hand-formatting was wrong in 3 places; fixed in your tree |
| `terraform init`/`plan` for bootstrap | **you ran it for real** (lock files, role ARN and bucket in `dev.tfvars`) | found an invalid ECR lifecycle rule (below) |
| Not run | real `helm lint/template`, `terraform validate/plan` for the cluster stack, any workflow on a runner, anything on a cluster | see "Still unverified" |

## Findings

**Fixed in this delivery**
1. **Region split (critical).** `bootstrap/variables.tf` defaulted to `ap-south-1` while the cluster stack, `backend-dev.hcl`, the Makefile and all workflows used `us-east-1`. The S3 backend `region` must match the bucket and every ECR step must look where the repos are, so the first cluster `terraform init` and every image push/describe would have failed. Decision: **us-east-1 everywhere**. Bootstrap default reverted; `test_region_consistency.py` fails on any future disagreement.
2. **Unquoted shell variables** in `deploy.yml` (`helm lint` and `helm upgrade` steps, shellcheck SC2086). Quoted.
3. **Two go-live tests depended on this checkout's git history** (they asserted `RW-08` fails because `certs/` was committed once). They would fail in a fresh or shallow CI clone. They now skip unless the history actually contains `certs/`.

**Found and already fixed in your tree (acknowledged)**
- ECR lifecycle rule `tagPrefixList = ["sha-", ""]` (my Stage 12.1 file) is invalid; `tagPatternList = ["*"]` with a regression test is correct.
- `terraform fmt` alignment in `github_oidc.tf`, `eks.tf`, `vpc.tf`, `versions.tf`: `terraform.yml`'s `fmt -check` would have failed.

**Open: you need to act**
1. **Re-apply bootstrap in us-east-1.** The real bootstrap resources are in `ap-south-1`. The state bucket name only contains the account id, so it cannot be created in us-east-1 while it still exists in ap-south-1. Destroy bootstrap with `-var aws_region=ap-south-1` first (check the bucket is empty and no images need keeping), then apply with the default. The bucket name and role ARNs in your `dev.tfvars`/`backend-dev.hcl` stay valid because they do not contain the region.
2. **`infra/terraform/bootstrap/bootstrap-us-east-1.tfplan` is in the tree.** A saved plan can contain sensitive values. Delete it and ignore `*.tfplan` (and `.terraform/`, `certs/`). `.terraform.lock.hcl` should stay committed.
3. **`certs/` key material was in git history** (the RW-08 changes in your tree say so). Rotate that Kafka user in Aiven and scrub history; until then the go-live check should keep failing in your checkout.
4. **`ci.yml` was missing from this dump** (and the previous one). Confirm it still exists in the repo; this validation used the Stage 12.8 copy.
5. **`ci.yml` pre-existing bug, outside Phase 12:** four `pip install` steps contain unquoted version specifiers (e.g. `pydantic>=2.13.4`). The shell treats `>=2.13.4` as an output redirection, so the version is ignored (unpinned install) and a stray file named `=2.13.4` is created. Quote them: `"pydantic>=2.13.4"`. (actionlint: SC2261 at roughly lines 35, 138 and 493.)
6. `bootstrap/README.md` now contains your local Windows paths (`A:\PatientVectorHub\...`); replace with `-chdir=infra/terraform/bootstrap` so the doc works for everyone. The real AWS account id is committed in `dev.tfvars`/`backend-dev.hcl` (not a secret, but be deliberate).

## Still unverified (unchanged from ADR-019…027)
Real `helm lint`/`helm template` (CI job exists, never run); `terraform validate`/`plan` of the cluster stack; GitHub Environments and repo variables; ALB health-check annotation, Pod Identity ↔ Vault KMS, Keycloak 26.8 env names, KEDA operator label, FQDN egress (alpha), `kubectl port-forward` smoke test on a runner, `gh run list --commit`; every runbook command. Real-PHI gates PHI-01..10 remain unmet by design. The api-gateway/ingestion unit tests (including your new `test_kafka_utils.py`) were not run here: the service dependencies are not installed in this environment.




## Addendum: validation of the deployment-driven changes (2026-12-13)
- Reviewed: IRSA switch, CI gate via `gh api`, Redis/celery-beat pod fixes, explicit AZs, apply role in `cluster_admin_arns`, network-policy ordering. All consistent; `test_deploy_validation.py` pins them.
- **Defect fixed:** the celery-beat and kafka-consumer exec probes matched their own `python3 -c` command line, so they always returned 0 and could never restart a dead pod. Now they exclude their own PID. Proven by running the rendered probes in a clean PID namespace (nothing running → exit 1; target running → exit 0); the test fails if the exclusion is removed.
- **Hardened:** the CI gate matches the workflow by path (`.github/workflows/ci.yml`) instead of a hard-coded numeric `workflow_id`, which breaks on repo recreation or rename.
- Test fix: the key-material test skips when the tree is not a git checkout.
- Open: temporary aiokafka DEBUG logging in `api-gateway/src/main.py`; `*.tfplan` files still in the tree; `ci.yml` missing from dumps and its unquoted `pip install` specifiers; stale Pod Identity wording elsewhere (see ADR-022 addendum).
- Unverified: real `helm lint/template`, `terraform validate/plan`, workflows on a runner, the `.path` field format of the runs API.
