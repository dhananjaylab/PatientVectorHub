# 01 — Review window: open and close

## Open
1. `make golive-check` must report no FAIL.
2. Terraform (GitHub): Actions -> **Terraform** -> run `apply` from `main`, approve in the `infrastructure` Environment. Local alternative: `make terraform-apply`.
3. Actions -> **Deploy**: environment `dev` (or `staging`/`production`), blank SHA = this commit. Approve. The workflow installs Vault and KEDA, then `pvh-app`, then smoke-tests it.
4. `make golive-check-live` (Deployments available, ALB hostname assigned, ScaledObject Ready) and `make vault-status` (expect `Sealed false`, Seal Type `awskms`).
5. Reviewers reach the API at the ALB hostname (`make ingress-hostname`). It is HTTP-only and limited to `ingress.inboundCidrs`; add the reviewers' CIDRs if they get no answer. Keycloak is cluster-internal: `make keycloak-port-forward`.

## Close
1. Actions -> **Terraform** -> `destroy`, approve. It uninstalls the Helm releases and Vault's volume, waits for the load balancer to disappear, then destroys the VPC and cluster. Local alternative: `make terraform-destroy`.
2. Aiven (Postgres, Kafka) and Weaviate/Qdrant Cloud keep running and keep their data; the cluster, Vault, Redis and queued tasks do not.
3. Confirm nothing is left billing: see `docs/runbooks/06-teardown-and-recovery.md`.

## Things that disappear with the cluster
- Vault contents and the periodic app token (re-created by the bootstrap hook next window).
- Redis (`doc-ingest` queue): in-flight and queued Celery tasks are lost; re-ingest documents that did not finish.
- Keycloak users survive (separate `keycloak` DB on Aiven); the bundled realm re-imports (`keycloak.importRealm`).

## First live window: verify the things this repo could not
Tick RW-11 only after each is observed on the real cluster:
- ALB targets healthy on `/health` (the health-check annotation is unverified on Auto Mode, ADR-021).
- `kubectl -n pvh get pods`: every pod Running; Vault unsealed via KMS (IRSA, see ADR-022 addendum).
- Keycloak starts with the chosen env names (ADR-023).
- KEDA scales celery-worker on the `doc-ingest` list; tune the per-replica target of 8 (ADR-024).
- Egress to Aiven works on the derived ports (ADR-025). Only then try `networkPolicies.fqdnEgress.enabled` (alpha, needs the network policy controller).
- The real `helm lint`/`helm template` job in `.github/workflows/ci.yml` and `terraform validate` pass (ADR-026).
