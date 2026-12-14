# ADR-025: Stage 12.7 — Aiven connectivity, FQDN egress policy, Kafka mTLS, DR script retired

Status: Accepted (Stage 12.7). Builds on ADR-019/020/022/023/024.

## Context
- Chart defaults assumed Aiven Postgres on 5432 and Kafka on 9092. Aiven gives each service its **own port** (e.g. 24321 / 24324), so the managed-service egress rules would have blocked the real endpoints.
- Aiven Kafka uses a private project CA: pods need `ca.pem` (and a client cert/key for mTLS). The chart delivered none of it.
- Egress to managed services was `0.0.0.0/0` on a port (no stable CIDRs).
- `scripts/dr_switch_to_qdrant.sh` targeted a self-hosted topology that ADR-019 replaced with managed Weaviate/Qdrant Cloud.

## Decisions (user-confirmed)
1. **Derived ports + FQDN policy, flag off.** Ports are parsed from `DATABASE_URL`, `KAFKA_BROKERS` and `keycloak.db.host`/URL (blank `aivenPostgresPort`/`aivenKafkaPort` = derive; fallback 5432/9092; explicit values override). An opt-in `networkPolicies.fqdnEgress.enabled` emits per-workload `ApplicationNetworkPolicy` (`networking.k8s.aws/v1alpha1`, `domainNames`) and removes the broad `0.0.0.0/0` rules from the app and Keycloak policies. Default **off**.
2. **Kafka client certificate (mTLS).** `kafkaTls.enabled` + `kafkaTlsSecrets.{caPem,serviceCert,serviceKey}` → Secret `pvh-app-kafka-tls`, mounted (0440, `fsGroup: runAsUser`) into api-gateway, celery-worker, kafka-consumer; ConfigMap gets `KAFKA_SECURITY_PROTOCOL=SSL`, `KAFKA_SSL_CAFILE/CERTFILE/KEYFILE`. `mode: sasl` is supported (CA only + SASL secrets). Use a dedicated Aiven user, not `avnadmin`.
3. **`dr_switch_to_qdrant.sh` retired.** DR = flip `VECTOR_BACKEND` (`helm upgrade --set env.VECTOR_BACKEND=qdrant`, pods restart). Dual-write keeps Qdrant warm; there is no reconciliation job.

## Design notes
- Helpers: `pvh-app.urlHost/urlPort/pgPort/kafkaPorts/kafkaHosts/keycloakDbPort/managedEgress`, regex-based (Helm's `urlParse` panics on some credential characters). Passwords with `%40`/`%2F` are covered by tests.
- FQDN mode **fails closed**: render error if a required hostname (Postgres, Kafka, Weaviate/Qdrant URL, Keycloak DB host) is empty.
- Preflight guard now also checks Kafka TLS material and `env.KAFKA_BROKERS`.
- `ApplicationNetworkPolicy` hosts: Postgres, Kafka, Weaviate (+`grpc-` host), Qdrant (443-style ports 6333/6334), plus `fqdnEgress.extraDomains` (LLM providers, HF endpoints, R2).

## Bug found and fixed (from Stage 12.5)
`keycloak.yaml` computed its checksum by `include`-ing **itself** → infinite recursion at render time. Never caught because no render had ever been run. Now `checksum/secret` hashes the keycloak values.

## Unverified / limitations
- **Real `helm lint/template` was never run.** Rendering used a stdlib-only Go harness (`infra/helm/tests/render_harness`) that approximates Helm/sprig. It is not Helm; CI must run real `helm lint` and `helm template`.
- ApplicationNetworkPolicy is alpha, EKS Auto Mode only, and needs the network policy controller enabled (`amazon-vpc-cni` ConfigMap `enable-network-policy-controller: "true"`); enforcement is DNS-TTL based. Behaviour on a real cluster is untested.
- The `grpc-` Weaviate host convention and the `extraDomains` list are unverified.
- In FQDN mode the setup Jobs/Vault policies keep broad 443.
- Without the flag, Aiven egress remains `0.0.0.0/0` on the derived port.
- `sslmode=require` encrypts but does not verify the Postgres CA.
- Kafka client cert files are in a Secret; private key handling = treat as production secret, rotate if ever committed.
- Carried from earlier stages: Keycloak 26.8.2 env names, KEDA operator label, IRSA ↔ Vault awskms (resolved: ADR-022 addendum), ALB health-check annotation.

## Security finding
The uploaded working tree contained `certs/service.key` (private key), `service.cert` (CN=avnadmin) and `ca.pem`. If these were ever committed or pushed, revoke/rotate them in Aiven and create a dedicated Kafka user. Keep `certs/` out of git; pass material via GitHub secrets (`KAFKA_CA_PEM`, `KAFKA_SERVICE_CERT`, `KAFKA_SERVICE_KEY`).
