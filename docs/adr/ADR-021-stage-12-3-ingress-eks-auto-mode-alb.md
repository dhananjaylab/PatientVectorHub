# ADR-021: Stage 12.3 — Ingress via EKS Auto Mode ALB (HTTP-only for now)

**Status:** Accepted · **Phase:** 12 · **Builds on:** ADR-019, ADR-020

## Context
api-gateway was reachable only through `kubectl port-forward`. ADR-019
left ingress technology and domain undecided. Research at decision time:
Kubernetes retired ingress-nginx in March 2026 (no further fixes), and
EKS Auto Mode ships a managed ALB controller
(`eks.amazonaws.com/alb`, configured with `IngressClassParams`).

## Decisions (user inputs)
1. **EKS Auto Mode built-in ALB.** Nothing to install per review window.
   Chosen over Gateway API + a third-party controller (extra CRDs and a
   controller to install on every apply/destroy) and over no ingress.
2. **No domain → HTTP only.** ACM cannot certify `*.elb.amazonaws.com`.
   Accepted for synthetic-data review windows. Guards enforce this:
   the chart fails to render if the ALB is internet-facing and HTTP-only
   without an `inboundCidrs` allow-list, if the allow-list contains
   `0.0.0.0/0`, or if `ALLOW_REAL_PHI=true` without a certificate.
   `prod.yaml` keeps ingress off.
3. **NetworkPolicy:** the ALB isn't a pod (target type `ip` → traffic
   from ENIs in the VPC), so api-gateway's ingress rule now uses an
   `ipBlock` of the VPC CIDR (`ingress.sourceCidr`, tested equal to
   Terraform's `vpc_cidr` default) instead of an `ingress-nginx` pod.

## Consequences
Adding a domain later is values-only (`host`, `certificateArns`, DNS).
Auto Mode differs from the self-managed AWS LBC: API group
`eks.amazonaws.com/v1`, `certificateARNs`, `spec.ingressClassName` only,
no `group.name` annotation — tests pin these.

## Not verified
`helm lint`/render, ALB provisioning, and the `healthcheck-path`
annotation on Auto Mode (undocumented there; if targets are unhealthy,
check it first) were not run. Grafana/Jaeger policies in
`30-observability.yaml` still name ingress-nginx (uncharted).
