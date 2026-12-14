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
# The KMS key + the IRSA role for Vault are created here (Stage 12.1; IRSA since the ADR-022 addendum)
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

data "aws_iam_policy_document" "vault_unseal_assume" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [module.eks.oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "${module.eks.oidc_provider}:sub"
      values   = ["system:serviceaccount:pvh:vault"]
    }

    condition {
      test     = "StringEquals"
      variable = "${module.eks.oidc_provider}:aud"
      values   = ["sts.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "vault_unseal" {
  name               = "pvh-${var.environment}-vault-unseal"
  assume_role_policy = data.aws_iam_policy_document.vault_unseal_assume.json
}

resource "aws_iam_role_policy" "vault_unseal" {
  name   = "kms-auto-unseal"
  role   = aws_iam_role.vault_unseal.id
  policy = data.aws_iam_policy_document.vault_unseal.json
}
