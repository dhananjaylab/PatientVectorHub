# infra/terraform/bootstrap/variables.tf

variable "aws_region" {
  description = "AWS region for the state bucket, ECR repos, and OIDC role."
  type        = string
  default     = "ap-south-1"
}

variable "github_repo" {
  description = "GitHub owner/repo allowed to assume the deploy role via OIDC."
  type        = string
  default     = "dhananjaylab/PatientVectorHub"
}

variable "github_environments" {
  description = <<-EOT
    GitHub Environment names deploy.yml gates on. The OIDC trust policy
    only allows tokens whose `environment` claim matches one of these --
    a PR from a fork, or a push to an arbitrary branch with no
    environment, cannot assume the role even if the repo name matches.
  EOT
  type        = list(string)
  default     = ["dev", "staging", "production"]
}

variable "ecr_image_retention_count" {
  description = "How many tagged images to keep per ECR repo before older ones expire (cost control, not security)."
  type        = number
  default     = 15
}

variable "github_infra_environment" {
  description = <<-EOT
    GitHub Environment that gates Terraform apply/destroy in
    .github/workflows/terraform.yml (Stage 12.8). Create it in the repo
    settings with required reviewers and a deployment-branch rule of
    `main`; the apply role's OIDC trust only accepts this environment, so
    those two settings ARE the access control for infrastructure changes.
  EOT
  type        = string
  default     = "infrastructure"
}

variable "terraform_apply_policy_arn" {
  description = <<-EOT
    Managed policy attached to the Terraform apply role. Defaults to
    AdministratorAccess because the cluster stack creates VPC, EKS, IAM
    roles, KMS keys and Pod Identity associations; narrow it later by
    pointing this at a customer-managed policy once a real apply has
    shown exactly which actions are used.
  EOT
  type        = string
  default     = "arn:aws:iam::aws:policy/AdministratorAccess"
}
