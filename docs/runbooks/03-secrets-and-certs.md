# 03 — Secrets and certificates

Secrets are GitHub secrets -> a generated values file -> a plain Helm Secret (ADR-020). The values file is deleted at the end of every deploy job.

## Aiven Kafka client certificate (mTLS)
1. In Aiven, create a **dedicated** Kafka user (not `avnadmin`) and download its certificate, key and the project CA.
2. Update the GitHub secrets `KAFKA_CA_PEM`, `KAFKA_SERVICE_CERT`, `KAFKA_SERVICE_KEY`.
3. Run **Deploy**. The Secret `pvh-app-kafka-tls` changes and the three Kafka-using Deployments roll (a `checksum/kafka-tls` annotation forces it; Kafka clients read the files only at startup).
4. Revoke the old user/certificate in Aiven.
Never commit these files. If `make golive-check` reports key material tracked by git (RW-08), treat the key as compromised: rotate it, and remove it from history.

## Other credentials
- `DATABASE_URL`, `DATABASE_URL_SYNC`, Weaviate/Qdrant keys, LLM keys: change the GitHub secret, run **Deploy**. Keycloak's DB password is separate (`keycloakSecrets`).
- `AWS_DEPLOY_ROLE` (secret) and `AWS_IMAGE_PUBLISH_ROLE`, `AWS_TF_PLAN_ROLE`, `AWS_TF_APPLY_ROLE`, `TFSTATE_BUCKET`, `PVH_DEPLOY_ROLE_ARN`, `PVH_DEPLOY_ROLE_NAME` (variables): outputs of `terraform -chdir=infra/terraform/bootstrap output`; see `infra/terraform/README.md`.

## Vault app token
The app reads a **periodic** token from a Secret; nothing in the app renews it (ADR-022). `vault.tokenPeriod` is 768h (32 days). Vault is ephemeral, so each window starts with a fresh token from the bootstrap hook, which re-mints it when the token is missing or invalid (not merely old). If a long-lived window's token expires, run **Deploy** again. `make vault-status` shows whether Vault is unsealed.
