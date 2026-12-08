# 06 — Teardown problems and recovery

Normal path: `docs/runbooks/01-review-window.md` (Terraform `destroy`, or `make terraform-destroy`). Order matters: Helm releases and Vault's volume first, then the VPC and cluster (`make vault-teardown keda-teardown` does the first half).

## Destroy stops: "no Kubernetes access"
The Terraform apply role is cluster admin only if it **created** the cluster. For a laptop-created cluster, add the role's ARN to `cluster_admin_arns` and apply once, or run `make vault-teardown keda-teardown` locally first.

## Destroy hangs on the VPC / subnets
A load balancer (or its network interfaces) still exists. In the EC2 console, find load balancers in the VPC, delete them, retry. Cause: `pvh-app` was not uninstalled before the destroy.

## Orphans that keep billing
- EBS volume from Vault's PVC (`make vault-teardown` deletes the PVC first).
- Load balancers and ENIs (above).
- The Vault unseal KMS key is scheduled for deletion with a 7-day window, so it is not gone instantly (and still bills until then).
- ECR images and the Terraform state bucket live in `bootstrap/` and are **not** removed by a window's destroy.

## State lock stuck
The S3 backend uses native lock files (`use_lockfile`, Terraform >= 1.10). If a run was killed, `terraform force-unlock <id>` (the id is in the error) after confirming no other run is active (the workflow serialises runs with one concurrency group).

## Cluster gone but Helm releases remembered
Nothing to do: releases live in the cluster. Next window starts clean; the bootstrap hook re-creates Vault state.
