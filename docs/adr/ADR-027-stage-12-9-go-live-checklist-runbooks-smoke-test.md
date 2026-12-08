# ADR-027: Stage 12.9 — Go-live checklist, runbooks, machine-checkable gates, post-deploy smoke test

Status: Accepted (Stage 12.9). Closes the Phase 12 stage list (12.0–12.9).

## Context
Phases 12.0–12.8 built the ephemeral EKS platform and its pipelines. What was missing: one place stating what must be true before a review window, and — more importantly — what must be true before **real PHI** is allowed, plus operating procedures nobody had to reconstruct from ADRs, and a deploy that confirmed the app was actually healthy.

## Decisions (user-confirmed)
1. **Scope: review-window readiness + explicit real-PHI gates.** Part A of `docs/GO_LIVE_CHECKLIST.md` (RW-01..11) covers running the ephemeral environment on synthetic data. Part B (PHI-01..10) lists what blocks real PHI. **None of Part B is met and none was implemented here**; the render-time guards (ephemeral Vault, no TLS, seeded Keycloak realm) keep enforcing the most important ones independently.
2. **Machine-checkable.** `scripts/golive_check.py` + `make golive-check`, `golive-check-live`, `golive-check-phi`. Offline checks read the repo (they prove guards and gates are *written*, not that they work); `--live` runs kubectl checks (Deployments available, ALB hostname, ScaledObject Ready); `--target phi` evaluates the gates against a value shape and exits non-zero until all are met. MANUAL items pass only when ticked in the checklist.
3. **Smoke test: health only.** After `helm upgrade --atomic --wait`, deploy.yml port-forwards to the API Service, requires `/health` and a `/ready` with HTTP 200 **and** `postgres == "ok"` (the endpoint returns 200 for `not_initialized`, which must not pass a deploy), and requires the Ingress to have an ALB hostname. No data is written.

## Runbooks (`docs/runbooks/`)
01 review window (open/close, what disappears, first-live-window verification list), 02 deploy and rollback, 03 secrets and certs, 04 vector-store failover, 05 incident triage, 06 teardown problems. `RW-06` fails if a runbook cites a make target, workflow or runbook that does not exist.

## Findings made while writing them
- **No monitoring runs in the cluster.** The Phase 10 alert rules and Grafana belong to the docker-compose stack; the EKS chart deploys no Prometheus/Alertmanager/Grafana (it only allows a `prometheus` pod to scrape). Nothing alerts on the cluster today. Recorded as gate PHI-06 and stated at the top of the triage runbook; a test asserts the chart still ships no monitoring images.
- **Rotating the Kafka client certificate did not restart pods** (Stage 12.7): the Secret is read at client startup and the Deployments only checksummed `config` and `secret`. Fixed: a `checksum/kafka-tls` annotation (only when `kafkaTls.enabled`) on api-gateway, celery-worker and kafka-consumer.
- **The GitHub runner cannot reach the ALB** (it is not on `ingress.inboundCidrs`), so the smoke test uses port-forward for pod health and only checks that the ALB has a hostname. Public reachability of the ALB is **not** tested by the pipeline.
- `RW-08` (key material): the working tree uploaded for this stage still contains `certs/` key files. Untracked files give WARN; files tracked by git give FAIL ("rotate, remove from history").
- The dump for this stage did not contain `.github/workflows/ci.yml`; the Stage 12.8 copy was used for testing only and is not part of this delivery.

## Verified vs. not
- Verified: the script's checks and exit codes against the repo and against mutated copies (each auto check was broken on purpose and failed correctly); live checks against canned kubectl JSON; the smoke script run for real against a fake HTTP server and fake kubectl (pass for postgres ok; fail for `not_initialized` and for a 503); bash/Python syntax of the embedded script; the checksum annotation through the render harness; full chart + Terraform suite.
- **Not verified:** nothing has run on a real cluster or a real runner. `kubectl port-forward` behaviour in the runner, the `/ready` response from a real deployment, the live checks against a real API server, and every command in the runbooks are untested. The runbooks are written from the repository; RW-11 exists to force that verification in the first live window.
- `golive_check.py --live` needs `kubectl` configured for the cluster; it checks only namespace `pvh`.

## Phase 12 status
All stages 12.0–12.9 are implemented. Real-PHI readiness: **not ready** by design (Part B). The remaining work is operational: apply `bootstrap/`, set the repo variables and Environments, run the first window, tick RW-10/RW-11, then work through Part B.
