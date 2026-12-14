# ADR-022: Stage 12.4 — Vault Helm release with AWS KMS auto-unseal

Status: Accepted (Stage 12.4). Builds on ADR-019 (ephemeral EKS, self-hosted Vault + KMS auto-unseal).

## Decisions (user-confirmed)
1. **Ephemeral Vault + hard guard.** Vault data (Transit `phi-key`) and its KMS key die with the review cluster. The pvh-app chart refuses to render when `env.ALLOW_REAL_PHI=true` while `vault.ephemeral=true` (`templates/vault-guard.yaml`). Durable Vault (snapshots / persistent KMS + storage) is a go-live gate item.
2. **App auth = periodic token in a Secret.** A bootstrap Job inits Vault, writes the `pvh-app` policy and mints a renewable periodic orphan token stored as `<release>-vault-token` (key `VAULT_TOKEN`, read via envFrom, optional, listed last). No app code change; the Kubernetes auth method was not adopted. Nothing renews the token, so it expires after `vault.tokenPeriod` (768h) and is re-minted on the next `helm upgrade` only if invalid.
3. **Vault 1.21.x** via official chart 0.32.0 (chart 0.34.x is Vault 2.0).

## Design
- Separate release `vault` in namespace `pvh` (values: `infra/helm/values/vault.yaml`); SA `vault` matches Terraform's Pod Identity association (tested). Standalone, `file` storage on a `pvh-gp3` PVC (Auto Mode has no default StorageClass; `infra/k8s/storageclass-pvh-gp3.yaml`, provisioner `ebs.csi.eks.amazonaws.com`).
- Seal: `seal "awskms" {}` with key id and region from env, set by `make vault-install` from `terraform output vault_unseal_kms_key_arn`.
- Bootstrap (`files/vault_bootstrap.py`, hook weight -30): idempotent; stores root token + recovery key in `<release>-vault-init` immediately after init (break-glass, synthetic-data clusters only). RBAC limited to the two named Secrets (+ create).
- NetworkPolicies: Vault ingress from api-gateway / vault-bootstrap / `pvh-seed-job`; egress to KMS :443 and Pod Identity Agent 169.254.170.23:80; setup-job egress policy (db-migrate, weaviate-schema-setup, keycloak-realm-import, vault-bootstrap).
- Teardown: `terraform-destroy` depends on `vault-teardown` (uninstall pvh-app and vault, delete Vault PVC) so EBS volumes and the Auto Mode ALB are not orphaned.

## Correction to Stage 12.2
Hook Jobs ran before the regular ConfigMap/Secret/ServiceAccount existed on first install, so they would hang. Those resources (and the Jobs' script ConfigMaps) are now pre-install hooks (weight -100/-99). Job pod labels now carry distinct `app.kubernetes.io/name` values so they are not behind the api-gateway Service and can be targeted by NetworkPolicy (default-deny had silently starved them of egress on upgrades). Side effect: hook resources are not removed by `helm uninstall`.

## Unverified / known limitations
- No `helm lint/template` or AWS access was available: checks are static pytest only.
- UNVERIFIED: Vault's AWS SDK using EKS Pod Identity credentials for awskms. First window: `make vault-status` must show Seal Type awskms, Sealed false. Fallback: IRSA.
- In-cluster Vault listener is plaintext HTTP; single node, no HA/snapshots.
- Root token sits in a K8s Secret (synthetic data only).
- `30-observability.yaml` still names ingress-nginx; ALB health-check annotation unverified on Auto Mode (from 12.3).




## Addendum (post-12.9, found during real deployment): IRSA replaces Pod Identity for Vault
Vault 1.21.2 uses AWS SDK for Go v1, which cannot use the Pod Identity container-credential endpoint, so awskms auto-unseal failed. The `vault-unseal` role now trusts the cluster OIDC provider (`sts:AssumeRoleWithWebIdentity`, subject `system:serviceaccount:pvh:vault`), the cluster sets `enable_irsa = true`, and the Vault ServiceAccount is annotated with the role ARN (Makefile and `deploy.yml`). The earlier "UNVERIFIED Pod Identity" item is resolved by this change. Other wording above that says Pod Identity (ADR-019, ADR-025, the plan, `infra/terraform/README.md`, the network-policy README) is historical for Vault. The 169.254.170.23:80 egress rule in `12-vault.yaml` is now unused and can be removed.
