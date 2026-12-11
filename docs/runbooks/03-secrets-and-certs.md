# 03 — Secrets and certificates

Secrets are GitHub secrets -> a generated values file -> a plain Helm Secret (ADR-020). The values file is deleted at the end of every deploy job.

## Aiven Kafka client certificate (mTLS)
1. In Aiven, create a **dedicated** Kafka user (not `avnadmin`) and download its certificate, key and the project CA.
2. Update the GitHub secrets `KAFKA_CA_PEM`, `KAFKA_SERVICE_CERT`, `KAFKA_SERVICE_KEY`.
3. Run **Deploy**. The Secret `pvh-app-kafka-tls` changes and the three Kafka-using Deployments roll (a `checksum/kafka-tls` annotation forces it; Kafka clients read the files only at startup).
4. Revoke the old user/certificate in Aiven.
Never commit these files. If `make golive-check` reports key material tracked by git (RW-08), treat the key as compromised: rotate it, and remove it from history.

## Other credentials
- Configure these in the selected GitHub Environment (`dev`, `staging`, or `production`) before running **Deploy**:
  - Secrets: `DATABASE_URL`, `DATABASE_URL_SYNC`, `WEAVIATE_URL`, `WEAVIATE_API_KEY`, `KEYCLOAK_ADMIN_PASSWORD`, `KEYCLOAK_DB_PASSWORD`, `KAFKA_CA_PEM`, `KAFKA_SERVICE_CERT`, `KAFKA_SERVICE_KEY`.
  - Variables: `KEYCLOAK_DB_HOST`, `KAFKA_BROKERS`, `INGRESS_INBOUND_CIDRS`.
- Set `INGRESS_INBOUND_CIDRS` to a comma-separated allow-list of reviewer public IPv4 CIDRs (for example `203.0.113.7/32`). `0.0.0.0/0` is rejected for the HTTP-only ALB.
- LLM keys and Qdrant credentials are optional for the default deployment, but can be set as GitHub secrets when their features are enabled.
- `AWS_DEPLOY_ROLE` (secret) and `AWS_IMAGE_PUBLISH_ROLE`, `AWS_TF_PLAN_ROLE`, `AWS_TF_APPLY_ROLE`, `TFSTATE_BUCKET`, `PVH_DEPLOY_ROLE_ARN`, `PVH_DEPLOY_ROLE_NAME` (variables): outputs of `terraform -chdir=infra/terraform/bootstrap output`; see `infra/terraform/README.md`.

## Vault app token
The app reads a **periodic** token from a Secret; nothing in the app renews it (ADR-022). `vault.tokenPeriod` is 768h (32 days). Vault is ephemeral, so each window starts with a fresh token from the bootstrap hook, which re-mints it when the token is missing or invalid (not merely old). If a long-lived window's token expires, run **Deploy** again. `make vault-status` shows whether Vault is unsealed.
