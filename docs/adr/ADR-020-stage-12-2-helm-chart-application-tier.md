# ADR-020: Stage 12.2 — Helm chart for the application tier

**Status:** Accepted · **Phase:** 12 · **Builds on:** ADR-019

## Context

Stage 12.1 left an EKS cluster with no workloads. The repo's real
deployables (read from the Dockerfiles, `docker-compose.yml` and the
inherited NetworkPolicies, not from the brainstorm docs) are two images:
`pvh-api` (api-gateway, with rag-engine and vector-store linked in
process — rag-engine has no Dockerfile of its own) and `pvh-workers`
(one image, three workloads differing only by `command`: celery-worker,
celery-beat, kafka-consumer). A repo refresh also brought small
application changes (ruff reformat; `normalize_asyncpg_pool_url` for the
raw asyncpg pool; typed `VECTOR_BACKEND`; explicit Weaviate tenant
registration; a lifespan double-yield fix). None change the deployment
shape; the Weaviate tenant change is why the schema Job exists as a hook.

## Decisions

1. **One chart, four workloads + Redis.** Labels are
   `app.kubernetes.io/name: <component>` because the inherited
   NetworkPolicies select on them. Metrics ports 9101/9102/9103 follow
   those policies. celery-beat is a fixed single replica with
   `Recreate`. Redis is in-cluster (no managed alternative here).
2. **Secrets: plain Helm-templated Secret now** (user's choice). Real
   values arrive via `--set-string`; values.yaml ships them empty.
   Stage 12.4 (Vault) replaces the source without touching Deployments,
   which consume it by name via `envFrom`.
3. **Setup as Helm hooks** (`pre-install,pre-upgrade`): alembic
   migration reuses the api-gateway image; Weaviate-schema and Keycloak
   scripts aren't in either image, so they are bundled in `files/`,
   mounted from a ConfigMap and run on `python:3.11-slim`. A test
   byte-compares the bundled copies with their sources. Keycloak import
   is off by default (Keycloak isn't deployed by this chart).
4. **NetworkPolicies:** baseline, Keycloak, Redis and app-egress are
   always on. The Postgres/Weaviate/Qdrant/Kafka ingress policies model
   in-cluster pods that don't exist here, so they sit behind
   `devTopologyPolicies.enabled=false`. New egress rules for Aiven and
   the vector clouds are broad ipBlock/port rules (no stable CIDRs);
   tightening is Stage 12.7.
5. **One environment (user's choice).** dev/staging/prod are values
   shapes on the single ephemeral cluster. Terraform targets no longer
   take `$(ENV)`; no staging/production tfvars will be built.
6. **Ingress** ships as a disabled template; technology is still open.

## Also fixed this stage

- `Makefile` and `deploy.yml` installed into `pvh-app`; everything else
  is keyed on `pvh`. Both fixed (`deploy.yml` via
  `patches/deploy.yml.helm-namespace.patch`, dry-run verified).
- `deploy.yml` input `production` vs file `prod.yaml`: mapped in the patch.
- Pre-existing `values/{dev,prod}.yaml` used a schema (`replicaCount.*`)
  no chart read; replaced, `staging.yaml` added. Chart adopts
  `deploy.yml`'s `image.registry` / `image.tag` contract and the
  `pvh-api` / `pvh-workers` repo names.
- Both Dockerfiles use `USER pvhuser` (a name), so `runAsNonRoot` alone
  fails admission; chart pins numeric `runAsUser: 1000` (assumption —
  confirm with `docker run --rm <image> id`).

## Not verified / not solved

`helm lint`/`template`/install were not run (no helm in the build
sandbox) — structural tests only. Celery `inspect ping` liveness is
cluster-wide, not per-pod. Confirm `deploy.yml`'s EKS name
`pvh-${ENV}` matches Terraform's `local.cluster_name`. Vault chart,
Keycloak chart, ingress/TLS, KEDA, egress tightening: later stages.
