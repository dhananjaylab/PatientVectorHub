# infra/terraform/cluster/envs/dev.tfvars
#
# Copy of the two role outputs from bootstrap/ -- run
#   terraform -chdir=../bootstrap output -raw github_deploy_role_arn
#   terraform -chdir=../bootstrap output -raw github_deploy_role_name
# after bootstrap/ has been applied once, and paste the results below.
# (Not read automatically -- see the comment in variables.tf on why
# these two stacks don't share a remote_state data source.)

environment = "dev"
aws_region  = "us-east-1"

github_deploy_role_arn  = "arn:aws:iam::429366505706:role/pvh-github-actions-deploy"
github_deploy_role_name = "pvh-github-actions-deploy"

# Additional IAM roles/users with kubectl/Helm access. Include the Terraform
# apply role so teardown can uninstall releases on clusters it did not create.
cluster_admin_arns = [
  "arn:aws:iam::429366505706:role/pvh-github-actions-tf-apply",
]

# Cheapest viable topology for a review-window cluster.
az_count           = 2
availability_zones = ["us-east-1a", "us-east-1b"]
single_nat_gateway = true
