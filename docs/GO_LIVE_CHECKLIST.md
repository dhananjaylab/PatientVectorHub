# Go-live checklist (Phase 12, Stage 12.9)

Machine-checked by `scripts/golive_check.py` (`make golive-check`, `make golive-check-live`, `make golive-check-phi`). A box is ticked by a person; the script reads the ticks for the MANUAL items. Item ids are checked against the script by `RW-07`.

## Part A — Review-window readiness (synthetic data only)

Run `make golive-check` before opening a window; it must report no FAIL.

- [ ] **RW-01** `ALLOW_REAL_PHI` is off in the chart defaults and every value shape. *(auto)*
- [ ] **RW-02** Vault guard blocks real PHI on the ephemeral Vault. *(auto, ADR-022)*
- [ ] **RW-03** Ingress (HTTP-only) and Keycloak (seeded realm) guards are present. *(auto, ADR-021/023)*
- [ ] **RW-04** Deploy is manual-only and gated on the `verify` job. *(auto, ADR-026)*
- [ ] **RW-05** ECR tags are immutable. *(auto, ADR-026)*
- [ ] **RW-06** Runbooks exist and cite only real make targets, workflows and runbooks. *(auto)*
- [ ] **RW-07** This checklist and the script list the same items. *(auto)*
- [ ] **RW-08** No key material is tracked by git or left in `certs/`. *(auto; WARN for untracked files)*
- [ ] **RW-09** The deploy workflow smoke-tests after the Helm upgrade. *(auto)*
- [ ] **RW-10** `ci.yml`, `deploy.yml` and `terraform.yml` have each succeeded once on a real runner, with the repo variables and Environments from `infra/terraform/README.md`. *(manual)*
- [ ] **RW-11** First live window: the unverified items in `docs/runbooks/01-review-window.md` were observed on a real cluster. *(manual)*

A ticked box means a person did it; for the auto items the script result is what counts, the box is a sign-off.

## Part B — Real-PHI go-live gates: NOT MET, BLOCKING

The platform must not receive real patient data until **every** item below is satisfied. Today none is. `make golive-check-phi` evaluates them against a value shape (default `prod`) and exits non-zero until they are met; the render-time guards in the chart enforce part of this independently (`ALLOW_REAL_PHI=true` fails to render on an ephemeral Vault, without a TLS certificate, or with the seeded Keycloak realm).

- [ ] **PHI-01** Durable Vault (`vault.ephemeral=false`), so Transit keys survive a cluster teardown. *(auto from values; ADR-022)*
- [ ] **PHI-02** ALB serves TLS on a real domain (`ingress.host` and `ingress.certificateArns`). *(auto from values; ADR-021)*
- [ ] **PHI-03** A real Keycloak realm, not the bundled one with known-password test users (`keycloak.importRealm=false`), and the seeded users removed from the Keycloak DB. *(auto from values; ADR-023)*
- [ ] **PHI-04** FQDN egress allow-list enabled **and verified** on a real cluster. *(auto from values; ADR-025: the flag exists but is alpha and untested)*
- [ ] **PHI-05** Kafka client TLS enabled (`kafkaTls.enabled=true`). *(auto from values; ADR-025)*
- [ ] **PHI-06** Metrics, alerting and dashboards run **in the cluster**. Today the EKS chart deploys no Prometheus, Alertmanager or Grafana, so the Phase 10 alerts cannot fire there. *(manual)*
- [ ] **PHI-07** Secrets no longer come from a plain Helm Secret fed by GitHub secrets (Vault injection or External Secrets). *(manual; ADR-020)*
- [ ] **PHI-08** Business Associate Agreements signed with AWS, Aiven, Weaviate Cloud, Qdrant Cloud and every LLM provider, and `PHI_BAA_ACKNOWLEDGED` set deliberately. *(manual)*
- [ ] **PHI-09** Aiven Postgres backup **and restore** tested, and the Postgres CA verified (`sslmode=verify-full`; the chart uses `require`, which encrypts but does not verify). *(manual; ADR-025)*
- [ ] **PHI-10** Durable Vault backup/restore and unseal-key custody tested. *(manual)*

Also tune before real load: the KEDA per-replica target of 8 is a placeholder (ADR-024), and the deploy role is cluster admin and the Terraform apply role has `AdministratorAccess` (ADR-026).
