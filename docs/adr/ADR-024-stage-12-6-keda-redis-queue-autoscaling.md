# ADR-024: Stage 12.6 — KEDA autoscaling of celery-worker on the Redis queue

Status: Accepted (Stage 12.6). Builds on ADR-019/020/022/023.

## Context
The roadmap said: KEDA `ScaledObject` for celery-worker on `pvh_kafka_consumer_lag`. Reading the code showed that signal does not fit:
- `pvh_kafka_consumer_lag` is emitted by the **kafka-consumer** pod, sampled every 50 dispatches, as `highwater - committed`.
- That consumer calls `process_document.apply_async(queue="doc-ingest")` and commits immediately. A saturated worker pool therefore leaves Kafka lag near zero; the backlog accumulates in the **Redis list `doc-ingest`**.
- There is no Prometheus in the cluster to scrape the gauge for a Prometheus scaler.
- Stage 11.2 measured API-to-Kafka dispatch rate only; no per-worker processing throughput exists anywhere in the repo.

## Decisions (user-confirmed)
1. **Signal: Redis queue length.** KEDA `redis` trigger on list `doc-ingest` (address `redis:6379`, DB 0 = Celery broker). kafka-consumer keeps a **fixed** replica count; its CPU HPA (never enabled) is removed along with celery-worker's CPU HPA.
2. **Sizing: conservative placeholder.** `targetQueueLength: 8` waiting tasks per replica (2x the 4 concurrency slots), `maxReplicas: 6`. To be tuned from the first review window's real numbers.
3. **`minReplicas: 1`** (cheap, one warm worker; no scale-to-zero).

## Design
- `templates/scaledobject-celery-worker.yaml` (off in base values; on in dev/staging/prod shapes). With KEDA on, the Deployment omits `replicas`.
- KEDA is its own release in namespace `keda` (`make keda-install`, chart 2.21.0, `values/keda.yaml`, resources only); installed before pvh-app by `deploy-dev`/`deploy-staging` and by deploy.yml; `terraform-destroy` uninstalls it after pvh-app.
- `networkpolicy-keda.yaml`: Redis ingress from the KEDA operator pod in namespace `keda` (the existing Redis policy only admits chart pods).
- **Scale-down safety:** KEDA counts only *waiting* tasks, not in-flight ones, so an empty queue says nothing about busy workers. Scale-down is limited to 1 pod/min after a 300s stabilization window, and `terminationGracePeriodSeconds: 300` lets Celery's warm shutdown finish the current task (default 30s would SIGKILL; with `task_acks_late` that task is redelivered only after Redis's visibility timeout, default 1h, or by the 15-min `requeue_stale_documents` beat job).
- The Prometheus lag alerts (`>5000`, `>20000`) are unchanged: still valid as dispatch-lag alerts, no longer a scaler input.

## Unverified / limitations
- No helm / AWS / network access: static pytest only; `helm lint/template` not run; KEDA never installed here.
- UNVERIFIED: the KEDA operator pod label `app.kubernetes.io/name=keda-operator` (chart 2.21.0), and that chart 2.21.0 is the latest (README said so on 2026-12-04). Check `kubectl -n keda get pods --show-labels` and `make keda-status` (ScaledObject READY=True, ACTIVE false when idle).
- `targetQueueLength`, `terminationGracePeriodSeconds: 300` and `maxReplicas` are placeholders: no per-document duration or throughput has been measured.
- Redis address/DB are values (`redisAddress`, `redisDatabase`); if `REDIS_URL` is overridden to a different host/DB they must be changed with it.
- Redis is a single in-cluster pod without auth; KEDA's trigger uses none.
- Kafka-lag-based scaling of kafka-consumer was declined; revisit only if it proves to be a bottleneck.
