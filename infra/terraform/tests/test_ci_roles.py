"""Stage 12.8 tests: the OIDC roles behind the CI/CD gates (ADR-026).
Text-level checks on bootstrap/ and cluster/ -- NOT `terraform validate`/`plan`."""

from __future__ import annotations

import re
from pathlib import Path

TF = Path(__file__).resolve().parents[1]
OIDC = (TF / "bootstrap/github_oidc.tf").read_text()
OUT = (TF / "bootstrap/outputs.tf").read_text()
VARS = (TF / "bootstrap/variables.tf").read_text()
EKS = (TF / "cluster/eks.tf").read_text()


def block(text: str, header: str) -> str:
    """Body of the first top-level block whose header line starts with `header`."""
    start = text.index(header)
    depth, i = 0, text.index("{", start)
    for j in range(i, len(text)):
        depth += text[j] == "{"
        depth -= text[j] == "}"
        if depth == 0:
            return text[start : j + 1]
    raise AssertionError(header)


def test_four_distinct_roles_one_per_job_type():
    names = set(re.findall(r'resource "aws_iam_role" "(\w+)"', OIDC))
    assert names == {"github_deploy", "image_publish", "tf_plan", "tf_apply"}


def test_publish_role_trusts_only_main_branch_pushes():
    t = block(OIDC, 'data "aws_iam_policy_document" "publish_trust"')
    assert 'values   = ["repo:${var.github_repo}:ref:refs/heads/main"]' in t
    assert "StringLike" not in t


def test_plan_role_trusts_pull_requests_and_main_only():
    t = block(OIDC, 'data "aws_iam_policy_document" "tf_plan_trust"')
    assert "repo:${var.github_repo}:pull_request" in t
    assert "repo:${var.github_repo}:ref:refs/heads/main" in t
    assert "environment" not in t and "StringLike" not in t


def test_plan_role_is_read_only():
    assert "arn:aws:iam::aws:policy/ReadOnlyAccess" in OIDC
    pol = block(OIDC, 'data "aws_iam_policy_document" "tf_plan_state"')
    actions = set(re.findall(r'"(kms:\w+)"', pol))
    assert actions == {"kms:Decrypt", "kms:DescribeKey"}
    assert not re.search(r"s3:(Put|Delete)", pol)


def test_apply_role_trusts_only_the_infrastructure_environment():
    t = block(OIDC, 'data "aws_iam_policy_document" "tf_apply_trust"')
    assert "environment:${var.github_infra_environment}" in t
    assert "pull_request" not in t and "StringLike" not in t
    assert 'default     = "infrastructure"' in VARS


def test_apply_policy_is_a_variable_so_it_can_be_narrowed():
    assert "terraform_apply_policy_arn" in OIDC and "terraform_apply_policy_arn" in VARS
    assert "AdministratorAccess" in VARS  # the documented default


def test_deploy_role_can_no_longer_push_images():
    deploy = block(OIDC, 'data "aws_iam_policy_document" "deploy_permissions"')
    for forbidden in ("PutImage", "InitiateLayerUpload", "UploadLayerPart", "CompleteLayerUpload"):
        assert forbidden not in deploy
    assert "ecr:DescribeImages" in deploy


def test_publish_role_can_push_but_not_touch_eks_or_state():
    pub = block(OIDC, 'data "aws_iam_policy_document" "publish_permissions"')
    assert "ecr:PutImage" in pub and "ecr:DescribeImages" in pub
    for forbidden in ("eks:", "s3:", "iam:", "ec2:"):
        assert forbidden not in pub


def test_deploy_role_environments_unchanged():
    assert 'default     = ["dev", "staging", "production"]' in VARS


def test_outputs_expose_the_three_new_role_arns():
    for o in (
        "github_image_publish_role_arn",
        "github_tf_plan_role_arn",
        "github_tf_apply_role_arn",
    ):
        assert f'output "{o}"' in OUT


def test_deploy_role_has_cluster_admin_access_for_cluster_scoped_installs():
    entry = block(EKS, "github_deploy = {")
    assert "AmazonEKSClusterAdminPolicy" in entry
    assert "AmazonEKSEditPolicy" not in EKS  # regression: Edit cannot install Vault/KEDA
