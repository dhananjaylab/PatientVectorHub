# infra/terraform/cluster/eks.tf
#
# Auto Mode, not self-managed node groups: AWS owns node lifecycle,
# patching (weekly AMI refresh), OS hardening (Bottlerocket, immutable,
# no SSH), and the built-in NetworkPolicy enforcement engine. Chosen
# over classic managed node groups specifically because this cluster is
# stood up and torn down per review window (Dhananjay's Phase 12
# decision) -- there's no ongoing fleet to justify hand-tuning node
# groups, Karpenter, or AMI selection for. Verified current: EKS Auto
# Mode supports K8s up to 1.33 as of the terraform-aws-modules/eks v21
# release notes (Sept 2026).
#
# Identity: IRSA (IAM Roles for Service Accounts) for Vault's awskms seal.
# Vault 1.21.2 uses AWS SDK for Go v1, which does not support EKS Pod
# Identity's AWS_CONTAINER_AUTHORIZATION_TOKEN_FILE; IRSA injects
# AWS_WEB_IDENTITY_TOKEN_FILE + AWS_ROLE_ARN, which Go SDK v1 supports.
# See pod_identity.tf and ADR-022.

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.0" # verified current: 21.25.1 (Sept 18 2026)

  name               = local.cluster_name
  kubernetes_version = var.kubernetes_version
  enable_irsa        = true

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  endpoint_public_access  = true # Dhananjay applies from his own machine, not a bastion
  endpoint_private_access = true

  compute_config = {
    enabled    = true
    node_pools = ["general-purpose"]
  }

  # Access Entries replace the old aws-auth ConfigMap (verified current
  # as the terraform-aws-modules/eks v21 default -- authentication_mode
  # defaults to API, not API_AND_CONFIG_MAP).
  enable_cluster_creator_admin_permissions = true

  access_entries = merge(
    {
      github_deploy = {
        principal_arn = var.github_deploy_role_arn
        policy_associations = {
          deploy = {
            # Stage 12.8: cluster admin, not edit. deploy.yml installs Vault
            # and KEDA (ClusterRoles, CRDs, webhooks), applies a StorageClass
            # and creates the namespace -- all cluster-scoped, which the Edit
            # policy does not cover. Still gated by the environment-scoped
            # OIDC trust on this role.
            policy_arn   = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
            access_scope = { type = "cluster" }
          }
        }
      }
    },
    {
      for arn in var.cluster_admin_arns : "admin-${md5(arn)}" => {
        principal_arn = arn
        policy_associations = {
          admin = {
            policy_arn   = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
            access_scope = { type = "cluster" }
          }
        }
      }
    }
  )
}
