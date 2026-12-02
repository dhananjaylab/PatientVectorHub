# infra/terraform/cluster/pod_identity.tf
#
# This architecture needs very little pod-level AWS IAM: storage is
# Cloudflare R2, Postgres/Kafka are Aiven, vector stores/LLMs/embeddings
# are all external APIs -- none of that is AWS-IAM-shaped. The one
# confirmed need, from Q2 (Vault posture) in this Phase 12 design pass,
# is Vault's KMS auto-unseal: keep the existing self-hosted Vault
# (BUSL, zero application-code changes to vault_client.py's Transit
# calls) but stop it needing a manual `vault operator unseal` after
# every cluster recreation, since Vault runs inside this ephemeral
# cluster and gets torn down and reinitialized each review-window cycle.
#
# The KMS key + Pod Identity association are created here (Stage 12.1)
# because they're cluster-lifecycle infrastructure. The actual Vault
# Helm release, its `seal "awskms"` config stanza, and the Kubernetes
# auth method setup are Stage 12.4 -- deliberately not built yet.

resource "aws_kms_key" "vault_unseal" {
  description             = "PatientVectorHub Vault auto-unseal (${var.environment})"
  deletion_window_in_days = 7 # short window is fine -- a fresh Vault re-inits each cluster cycle anyway
  enable_key_rotation     = true
}

resource "aws_kms_alias" "vault_unseal" {
  name          = "alias/pvh-${var.environment}-vault-unseal"
  target_key_id = aws_kms_key.vault_unseal.key_id
}

data "aws_iam_policy_document" "vault_unseal" {
  statement {
    effect = "Allow"
    actions = [
      "kms:Encrypt",
      "kms:Decrypt",
      "kms:DescribeKey",
    ]
    resources = [aws_kms_key.vault_unseal.arn]
  }
}

resource "aws_iam_role" "vault_unseal" {
  name = "pvh-${var.environment}-vault-unseal"

  # EKS Pod Identity's trust policy is fixed and simple -- trusts the
  # pods.eks.amazonaws.com service principal, no per-cluster OIDC
  # provider or federation condition to maintain (that OIDC dance is
  # what IRSA required; Pod Identity replaces it).
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "pods.eks.amazonaws.com" }
      Action    = ["sts:AssumeRole", "sts:TagSession"]
    }]
  })
}

resource "aws_iam_role_policy" "vault_unseal" {
  name   = "kms-auto-unseal"
  role   = aws_iam_role.vault_unseal.id
  policy = data.aws_iam_policy_document.vault_unseal.json
}

# Stage 12.4: the `vault` ServiceAccount is created by the official
# hashicorp/vault chart from infra/helm/values/vault.yaml
# (server.serviceAccount.name: vault, release installed in namespace
# `pvh`). infra/helm/tests/test_vault_stage.py asserts this value and that
# file stay equal. Pod Identity matches namespace + SA name strings only.
# UNVERIFIED until the first review window: that Vault's AWS SDK uses the
# Pod Identity credential endpoint for the awskms seal (see ADR-022).
resource "aws_eks_pod_identity_association" "vault" {
  cluster_name    = module.eks.cluster_name
  namespace       = "pvh"
  service_account = "vault"
  role_arn        = aws_iam_role.vault_unseal.arn
}
