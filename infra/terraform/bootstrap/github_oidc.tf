# infra/terraform/bootstrap/github_oidc.tf
#
# .github/workflows/deploy.yml already has:
#   - uses: aws-actions/configure-aws-credentials@v4
#     with: { role-to-assume: "${{ secrets.AWS_DEPLOY_ROLE }}", aws-region: us-east-1 }
# That secret has nothing to point at yet -- this file creates the role
# and the trust relationship, and this stack's output prints the ARN to
# put in the repo's AWS_DEPLOY_ROLE secret.
#
# Thumbprint is fetched live (data.tls_certificate) rather than
# hardcoded -- AWS's own guidance notes GitHub's intermediate CA cert
# rotates, so a value copy-pasted from a blog post goes stale silently.

data "tls_certificate" "github_actions" {
  url = "https://token.actions.githubusercontent.com/.well-known/openid-configuration"
}

resource "aws_iam_openid_connect_provider" "github_actions" {
  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = [data.tls_certificate.github_actions.certificates[0].sha1_fingerprint]
}

# Trust policy: only workflow runs for this exact repo, deploying
# through one of the named GitHub Environments (dev/staging/production),
# may assume this role. A fork's PR, or a push with no environment
# gate, cannot -- the `environment:` claim only appears in the OIDC
# token when a job declares `environment:`, which every deploy job in
# deploy.yml already does.
data "aws_iam_policy_document" "deploy_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github_actions.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values   = [for env in var.github_environments : "repo:${var.github_repo}:environment:${env}"]
    }
  }
}

resource "aws_iam_role" "github_deploy" {
  name                 = "pvh-github-actions-deploy"
  assume_role_policy   = data.aws_iam_policy_document.deploy_trust.json
  max_session_duration = 3600
}

# Deliberately scoped, not AdministratorAccess: ECR push/pull for the
# two repos above, plus enough EKS/describe access for
# `aws eks update-kubeconfig` and `helm upgrade` to work against a
# cluster that cluster/ created. It does NOT include eks:CreateCluster,
# ec2:*, or iam:* -- Terraform applies for cluster/ run from Dhananjay's
# own credentials (or a separate, more privileged CI role), not this
# one. This role is for image push + Helm deploy only.
data "aws_iam_policy_document" "deploy_permissions" {
  statement {
    sid    = "EcrAuth"
    effect = "Allow"
    actions = [
      "ecr:GetAuthorizationToken",
    ]
    resources = ["*"] # GetAuthorizationToken does not support resource-level scoping
  }

  # Stage 12.8: images are built and pushed once by ci.yml (the
  # image-publish role below) and only PROMOTED by SHA here, so this role
  # no longer needs any push action -- just enough to confirm a tag exists.
  statement {
    sid    = "EcrDescribe"
    effect = "Allow"
    actions = [
      "ecr:DescribeImages",
      "ecr:BatchGetImage",
      "ecr:GetDownloadUrlForLayer",
      "ecr:BatchCheckLayerAvailability",
    ]
    resources = [for r in aws_ecr_repository.this : r.arn]
  }

  statement {
    sid    = "EksDescribeForKubeconfig"
    effect = "Allow"
    actions = [
      "eks:DescribeCluster",
      "eks:ListClusters",
      "eks:ListPodIdentityAssociations",
    ]
    resources = ["arn:aws:eks:${var.aws_region}:${data.aws_caller_identity.current.account_id}:cluster/pvh-*"]
  }

  statement {
    sid    = "EksDescribePodIdentityAssociation"
    effect = "Allow"
    actions = [
      "eks:DescribePodIdentityAssociation",
    ]
    resources = [
      "arn:aws:eks:${var.aws_region}:${data.aws_caller_identity.current.account_id}:podidentityassociation/pvh-*/*",
    ]
  }

  statement {
    sid    = "VaultUnsealKeyDescribe"
    effect = "Allow"
    actions = [
      "kms:DescribeKey",
    ]
    resources = ["arn:aws:kms:${var.aws_region}:${data.aws_caller_identity.current.account_id}:key/*"]
  }
}

resource "aws_iam_role_policy" "github_deploy" {
  name   = "pvh-github-actions-deploy-permissions"
  role   = aws_iam_role.github_deploy.id
  policy = data.aws_iam_policy_document.deploy_permissions.json
}

# ---------------------------------------------------------------------------
# Stage 12.8: three more roles, one per job type, so no single role can both
# push images, read state, and change infrastructure.
# ---------------------------------------------------------------------------

# 1. Image publish: ci.yml, push to main only (OIDC sub = ref:refs/heads/main).
#    No `environment:` on that job, so the deploy role's environment-scoped
#    trust cannot be used for it -- and should not be.
data "aws_iam_policy_document" "publish_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github_actions.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repo}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "image_publish" {
  name                 = "pvh-github-actions-image-publish"
  assume_role_policy   = data.aws_iam_policy_document.publish_trust.json
  max_session_duration = 3600
}

data "aws_iam_policy_document" "publish_permissions" {
  statement {
    sid       = "EcrAuth"
    effect    = "Allow"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }

  statement {
    sid    = "EcrPushOnly"
    effect = "Allow"
    actions = [
      "ecr:DescribeImages",
      "ecr:BatchCheckLayerAvailability",
      "ecr:GetDownloadUrlForLayer",
      "ecr:BatchGetImage",
      "ecr:PutImage",
      "ecr:InitiateLayerUpload",
      "ecr:UploadLayerPart",
      "ecr:CompleteLayerUpload",
    ]
    resources = [for r in aws_ecr_repository.this : r.arn]
  }

  # Repositories are KMS-encrypted with the bootstrap key.
  statement {
    sid       = "EcrKms"
    effect    = "Allow"
    actions   = ["kms:GenerateDataKey", "kms:Decrypt", "kms:DescribeKey"]
    resources = [aws_kms_key.tfstate.arn]
  }
}

resource "aws_iam_role_policy" "image_publish" {
  name   = "pvh-github-actions-image-publish-permissions"
  role   = aws_iam_role.image_publish.id
  policy = data.aws_iam_policy_document.publish_permissions.json
}

# 2. Terraform plan: pull requests (sub = pull_request) and main. Read-only.
#    Fork PRs never receive an OIDC token, so they cannot reach this role.
data "aws_iam_policy_document" "tf_plan_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github_actions.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repo}:pull_request", "repo:${var.github_repo}:ref:refs/heads/main"]
    }
  }
}

resource "aws_iam_role" "tf_plan" {
  name                 = "pvh-github-actions-tf-plan"
  assume_role_policy   = data.aws_iam_policy_document.tf_plan_trust.json
  max_session_duration = 3600
}

resource "aws_iam_role_policy_attachment" "tf_plan_readonly" {
  role       = aws_iam_role.tf_plan.name
  policy_arn = "arn:aws:iam::aws:policy/ReadOnlyAccess"
}

# ReadOnlyAccess does not include decrypting the KMS-encrypted state object.
# Plans run with -lock=false, so no write access to the bucket is granted.
data "aws_iam_policy_document" "tf_plan_state" {
  statement {
    sid       = "DecryptState"
    effect    = "Allow"
    actions   = ["kms:Decrypt", "kms:DescribeKey"]
    resources = [aws_kms_key.tfstate.arn]
  }
}

resource "aws_iam_role_policy" "tf_plan_state" {
  name   = "pvh-github-actions-tf-plan-state"
  role   = aws_iam_role.tf_plan.id
  policy = data.aws_iam_policy_document.tf_plan_state.json
}

# 3. Terraform apply/destroy: only the infrastructure Environment. Access
#    control = that Environment's required reviewers + `main`-only
#    deployment branches (GitHub settings, documented in the runbook).
data "aws_iam_policy_document" "tf_apply_trust" {
  statement {
    effect  = "Allow"
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github_actions.arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repo}:environment:${var.github_infra_environment}"]
    }
  }
}

resource "aws_iam_role" "tf_apply" {
  name                 = "pvh-github-actions-tf-apply"
  assume_role_policy   = data.aws_iam_policy_document.tf_apply_trust.json
  max_session_duration = 7200 # apply of EKS + destroy can run long
}

resource "aws_iam_role_policy_attachment" "tf_apply" {
  role       = aws_iam_role.tf_apply.name
  policy_arn = var.terraform_apply_policy_arn
}
