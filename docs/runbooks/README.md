# Runbooks (Phase 12, Stage 12.9)

Operating the **ephemeral review-window** environment. One EKS cluster (`pvh-dev`) is created for a review and destroyed after; `dev`, `staging` and `production` are value shapes and approval levels on it (ADR-019/020). Synthetic data only: real PHI is blocked by design until the gates in `docs/GO_LIVE_CHECKLIST.md` (Part B) are met.

| # | Runbook | Use it when |
|---|---|---|
| 01 | `docs/runbooks/01-review-window.md` | opening or closing a review window |
| 02 | `docs/runbooks/02-deploy-and-rollback.md` | shipping a commit, or undoing one |
| 03 | `docs/runbooks/03-secrets-and-certs.md` | rotating Aiven certs, GitHub secrets, the Vault app token |
| 04 | `docs/runbooks/04-vector-store-dr.md` | Weaviate Cloud is down: fail over to Qdrant Cloud |
| 05 | `docs/runbooks/05-incident-triage.md` | something is unhealthy, slow or backing up |
| 06 | `docs/runbooks/06-teardown-and-recovery.md` | destroy hangs or leaves orphans |

Check the repo-side readiness with `make golive-check` (add `make golive-check-live` against a running cluster).

Everything below was written from the repository. **None of it has been run against a real cluster yet**; the first live window is when to verify it (checklist item RW-11).
