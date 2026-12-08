# 04 — Vector store failover (Weaviate Cloud -> Qdrant Cloud)

Writes go to both stores (dual-write); reads come from Weaviate. Failover is a config flip, there is no script (ADR-025):

1. Confirm Weaviate Cloud is the problem (not the cluster): `/ready` and the api-gateway logs.
2. Make sure the Qdrant secrets are set and the schema exists (`jobs.qdrantSchemaSetup`, off by default; enable it once before you need it).
3. Fastest: `helm -n pvh upgrade pvh-app infra/helm/pvh-app --reuse-values --set env.VECTOR_BACKEND=qdrant` (keeps the previous secrets). Or change `env.VECTOR_BACKEND` in `infra/helm/values/<env>.yaml` and run **Deploy**. The pods restart; there is no live switch.
4. Verify a query returns results.

## Known limits
- Qdrant can lag: secondary write failures are logged and skipped, and **there is no reconciliation job**. Anything written while Qdrant was failing is missing from it.
- Qdrant has no keyword search: the BM25 half of hybrid search is skipped, results come from the vector half only.

## Fail back
Set `env.VECTOR_BACKEND=weaviate`, redeploy. Documents ingested while on Qdrant only are **not** copied back automatically; re-ingest them.
