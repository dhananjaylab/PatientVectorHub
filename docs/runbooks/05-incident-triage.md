# 05 — Incident triage

**Monitoring caveat:** the Phase 10 alert rules (`infra/prometheus/alert_rules.yml`) and Grafana exist for the docker-compose stack. The EKS chart deploys **no Prometheus, Alertmanager or Grafana**, so nothing alerts on the cluster. Use the checks below by hand. (Real-PHI gate PHI-06.)

## First five minutes
```
make golive-check-live
kubectl -n pvh get pods,ingress,scaledobject,hpa
kubectl -n pvh logs deploy/pvh-app-api-gateway --tail=100
make vault-status
```

| Symptom (matching alert) | Check | Likely action |
|---|---|---|
| API 5xx, `/ready` 503 (`PVHHttpErrorRateHigh`) | `/ready` JSON in the logs: which check failed | Postgres: Aiven status, `DATABASE_URL`, egress port. Note `/ready` stays 200 when Vault or Kafka are `not_initialized`, so read the JSON, not just the status code |
| Documents stuck, queue growing (`PVHKafkaConsumerLag*`) | `kubectl -n pvh get scaledobject,hpa`; worker pods | KEDA scales celery-worker on the Redis `doc-ingest` list (max 6). The consumer lag gauge only measures *dispatch* lag, so a stuck worker shows as queue length, not lag |
| Failed documents (`PVHDlqGrowthRate`) | `doc-dlq` topic in Aiven; worker logs for the reason | Fix the cause, then re-ingest |
| Vault errors (`PVHVaultOperationErrors`) | `make vault-status`; Vault pod logs | Sealed: check the KMS key and the IRSA role (`vault` ServiceAccount annotation, EKS OIDC provider). Pod restarted: ephemeral Vault lost its data, re-run **Deploy** to bootstrap (docs/runbooks/03-secrets-and-certs.md) |
| 403 spike (`PVHAccessDeniedSpike`) | api-gateway logs, Keycloak | Token/role problem, or someone probing |
| Cannot reach the ALB | `make ingress-hostname`; `ingress.inboundCidrs` | The ALB only admits the allow-listed CIDRs |
| Pods cannot reach Aiven/vector clouds | NetworkPolicy ports vs your URL ports; `fqdnEgress` flag | Ports are derived from `DATABASE_URL`/`KAFKA_BROKERS`; with FQDN mode on, check `kubectl -n pvh get applicationnetworkpolicy` and that the network policy controller is enabled |

## Escalate to a rollback
If the cause is the latest release: `docs/runbooks/02-deploy-and-rollback.md`.
