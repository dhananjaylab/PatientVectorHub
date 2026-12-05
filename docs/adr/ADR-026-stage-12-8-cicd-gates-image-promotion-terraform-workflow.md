# ADR-026: Stage 12.8 — CI/CD gates, image promotion by SHA, Terraform in GitHub Actions

Status: Accepted (Stage 12.8). Builds on ADR-018/019/020/024/025.

## Context
Reading the workflows against the Phase 12 design showed gaps:
- `deploy.yml` ran on **every push to main** and deployed to dev with no dependency on CI, while the EKS cluster exists only for review windows.
- Images were built inside the deploy job. ECR tags are `IMMUTABLE`, so re-running a deploy for the same SHA failed on `docker push`.
- No Terraform workflow existed; the deploy role (rightly) had no Terraform permissions.
- Environments are value shapes on **one** cluster, yet deploy.yml used `eks update-kubeconfig --name pvh-<environment>` and a Vault KMS alias built from the environment name: `staging`/`production` would have targeted resources that do not exist.
- The deploy role had EKS `AmazonEKSEditPolicy` (namespaced only) but the deploy installs Vault and KEDA (ClusterRoles, CRDs), a StorageClass and the namespace.
- The Stage 12.7 test helper errored when a real `helm` was on PATH.

## Decisions (user-confirmed)
1. **Manual deploys gated on green CI.** `deploy.yml` is `workflow_dispatch` only (environment + optional SHA). A `verify` job requires: run started from `main`, SHA is an ancestor of `main`, and a successful `ci.yml` push run exists for that SHA.
2. **Terraform in CI: plan on PR, manual apply/destroy.** `terraform.yml`: fmt + validate, read-only plan on PRs (comment), manual `plan|apply|destroy` from `main`. Apply uses the **saved plan** from the plan job (stale plans are refused); apply and destroy wait for the `infrastructure` Environment and use a separate role.
3. **Build once, promote by SHA.** `ci.yml` `publish-images` (push to main, after every test/scan job and the real-Helm job) builds, Trivy-scans **the exact image**, then pushes; skips images already in ECR (idempotent re-runs). Deploy never builds; it confirms both tags exist.
4. **One cluster, three approval levels.** All environments use `CLUSTER_NAME: pvh-dev`; the KMS alias uses it too. Production approval is a GitHub Environment setting.
5. **Deploy role = cluster admin** (user-confirmed over splitting add-ons into the apply role). Trust remains scoped to the three deploy Environments.

## Roles (bootstrap/, `github_oidc.tf`)
| Role | Trust (`sub`) | Permissions |
|---|---|---|
| `pvh-github-actions-deploy` | `environment:dev/staging/production` | ECR describe/pull only (**push removed**), EKS describe; EKS access = cluster admin |
| `pvh-github-actions-image-publish` | `ref:refs/heads/main` | ECR push + KMS for the repos |
| `pvh-github-actions-tf-plan` | `pull_request`, `ref:refs/heads/main` | `ReadOnlyAccess` + `kms:Decrypt` on the state key; plans run with `-lock=false` |
| `pvh-github-actions-tf-apply` | `environment:infrastructure` | `terraform_apply_policy_arn` (default `AdministratorAccess`) |

## Supply chain
New workflows pin every action by **commit SHA** (versions looked up with `git ls-remote`; `amazon-ecr-login` and `github-script` use annotated tags, so the peeled commit is pinned, not the tag object). New pins: checkout v7.0.1, configure-aws-credentials v6.3.2, amazon-ecr-login v2.2.0, setup-terraform v4.0.1, github-script v9.0.0, setup-helm v5.1.0, upload-artifact v7.0.2, download-artifact v8.0.2. Existing `ci.yml` jobs still use floating `@v4/@v5` tags (unchanged this stage; a follow-up should pin them).

## Verified vs. not
- Verified: workflow YAML parses; static pytest of the gates; three gates were broken on purpose and the matching tests failed; action SHAs resolved via `git ls-remote`; all Terraform tests pass.
- **Not verified:** no workflow has run on a real runner; `terraform init/validate/plan` and `helm lint` were never run here (the new `helm-chart` job and `terraform validate` step are the first real checks); GitHub Environment settings and repo variables are manual; `gh run list --commit/--status` flag support was not tested; the ELB wait loop and `kubectl auth can-i` teardown guard are untested.
- `AdministratorAccess` on the apply role is a deliberate placeholder: the only controls are the Environment's reviewers and `main`-only branches. Narrow it after a real apply shows the needed actions.
- `ReadOnlyAccess` can read more than strictly needed (including data-plane reads); acceptable for a PR plan role, but not minimal.
- A PR plan against a destroyed cluster shows a full create each time.
- Fork PRs get no OIDC token, so plan is skipped for them by design.
- The Terraform apply role is cluster admin only if it created the cluster; a laptop-created cluster needs its ARN in `cluster_admin_arns`, else the destroy teardown stops (by design).
- `bootstrap/` stays local: it creates the roles the workflows assume.

## Test-helper fix
`chart_render.available()` now depends on Go only and always uses the harness, even with `helm` on PATH (the 12.7 helper raised, so every render test errored on a machine with Helm installed). Real Helm is exercised by `ci.yml`.
