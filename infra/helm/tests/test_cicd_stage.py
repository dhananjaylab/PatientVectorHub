"""Stage 12.8 tests: CI/CD gates (ADR-026).

Static checks on the GitHub Actions workflows. These prove the gates are
WRITTEN into the files; they do not run GitHub Actions. Nothing here has been
exercised on a real runner.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import chart_render as cr
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WF = ROOT / ".github" / "workflows"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def load(name: str) -> dict:
    return yaml.safe_load((WF / name).read_text())


def triggers(doc: dict) -> dict:
    # PyYAML (YAML 1.1) parses the bare key `on` as boolean True.
    return doc.get("on") or doc.get(True)


def steps(doc: dict, job: str) -> list[dict]:
    return doc["jobs"][job]["steps"]


def step_text(step: dict) -> str:
    return str(step.get("run", "")) + str(step.get("with", ""))


def uses_refs(doc: dict, jobs: list[str] | None = None) -> list[str]:
    out = []
    for jname, job in doc["jobs"].items():
        if jobs is not None and jname not in jobs:
            continue
        out += [s["uses"] for s in job.get("steps", []) if "uses" in s]
    return out


DEPLOY = load("deploy.yml")
TERRAFORM = load("terraform.yml")
CI = load("ci.yml")


# ------------------------------------------------------------ pinning
@pytest.mark.parametrize("name", ["deploy.yml", "terraform.yml"])
def test_every_action_in_new_workflows_is_pinned_by_sha(name):
    for ref in uses_refs(load(name)):
        _, _, version = ref.partition("@")
        assert SHA_RE.match(version), f"{name}: {ref} is not pinned to a commit SHA"


def test_new_ci_jobs_pin_third_party_actions_by_sha():
    for ref in uses_refs(CI, ["helm-chart", "publish-images"]):
        if ref.startswith("actions/setup-python@"):
            continue  # same floating major the other ci jobs already use
        assert SHA_RE.match(ref.partition("@")[2]), ref


# ------------------------------------------------------------ deploy.yml
def test_deploy_is_manual_only_no_push_trigger():
    t = triggers(DEPLOY)
    assert set(t) == {"workflow_dispatch"}
    assert "sha" in t["workflow_dispatch"]["inputs"]
    assert t["workflow_dispatch"]["inputs"]["environment"]["options"] == [
        "dev",
        "staging",
        "production",
    ]


def test_deploy_never_builds_or_pushes_images():
    text = (WF / "deploy.yml").read_text()
    assert not re.search(r"docker\s+(build|push)", text)


def test_deploy_has_least_privilege_defaults_and_serialised_runs():
    assert DEPLOY["permissions"] == {}
    assert DEPLOY["concurrency"]["cancel-in-progress"] is False
    assert DEPLOY["jobs"]["deploy"]["permissions"] == {"id-token": "write", "contents": "read"}
    assert DEPLOY["jobs"]["verify"]["permissions"] == {"contents": "read", "actions": "read"}


def test_verify_requires_main_ancestry_and_green_ci_for_that_sha():
    run = "\n".join(step_text(s) for s in steps(DEPLOY, "verify"))
    assert "refs/heads/main" in run
    assert "merge-base --is-ancestor" in run
    assert "actions/runs?head_sha=$SHA" in run
    assert "branch=main&event=push&status=success" in run
    assert "select(.workflow_id == 297766897)" in run


def test_deploy_job_is_gated_on_verify_and_the_github_environment():
    job = DEPLOY["jobs"]["deploy"]
    assert job["needs"] == "verify"
    assert job["environment"] == "${{ inputs.environment }}"
    checkout = steps(DEPLOY, "deploy")[0]
    assert checkout["with"]["ref"] == "${{ needs.verify.outputs.sha }}"


def test_deploy_confirms_images_exist_before_touching_the_cluster():
    names = [s.get("name", "") for s in steps(DEPLOY, "deploy")]
    i_img = next(i for i, n in enumerate(names) if "images exist" in n)
    i_kube = names.index("Update kubeconfig")
    assert i_img < i_kube
    body = step_text(steps(DEPLOY, "deploy")[i_img])
    assert "describe-images" in body and "pvh-api" in body and "pvh-workers" in body


def test_all_environments_use_the_single_cluster():
    text = (WF / "deploy.yml").read_text()
    assert "CLUSTER_NAME: pvh-dev" in text
    assert not re.search(r"pvh-\$\{\{[^}]*environment", text), (
        "kubeconfig must not be per-environment"
    )
    vault = next(s for s in steps(DEPLOY, "deploy") if "Install Vault" in s.get("name", ""))
    assert "alias/${CLUSTER_NAME}-vault-unseal" in vault["run"]
    assert "ENV" not in vault.get("env", {})


def test_keda_installed_exactly_once_before_the_app_release():
    names = [s.get("name", "") for s in steps(DEPLOY, "deploy")]
    assert sum("Install KEDA" in n for n in names) == 1  # regression: duplicated step
    assert names.index("Install KEDA before the app release") < next(
        i for i, n in enumerate(names) if n.startswith("Helm deploy")
    )


def test_vault_must_be_unsealed_with_awskms_before_the_app_release():
    vault = next(s for s in steps(DEPLOY, "deploy") if "Install Vault" in s.get("name", ""))
    run = vault["run"]
    assert "vault status -format=json" in run
    assert "delete pod vault-0 --wait=true" in run
    assert "wait --for=condition=ContainersReady pod/vault-0" in run
    assert "get events --field-selector involvedObject.name=vault-0" in run
    assert "logs vault-0 --all-containers --tail=200" in run
    assert "rollout status statefulset/vault" not in run
    assert "rollout restart statefulset/vault" not in run
    assert "vault status -format=json" in run
    assert '.sealed == false and .type == "awskms"' in run
    assert "Vault did not auto-unseal with awskms" in run


def test_vault_pod_identity_is_verified_before_install():
    names = [s.get("name", "") for s in steps(DEPLOY, "deploy")]
    verify = next(
        s
        for s in steps(DEPLOY, "deploy")
        if s.get("name") == "Verify Vault Pod Identity association"
    )
    install = next(s for s in steps(DEPLOY, "deploy") if "Install Vault" in s.get("name", ""))
    assert names.index("Verify Vault Pod Identity association") < names.index(
        "Install Vault (KMS auto-unseal) before the app release"
    )
    assert "list-pod-identity-associations" in verify["run"]
    assert "describe-pod-identity-association" in verify["run"]
    assert "serviceAccount=='vault'" in verify["run"]
    assert "pvh-dev-vault-unseal" in verify["run"]
    assert "AWS_CONTAINER_CREDENTIALS_FULL_URI" in install["run"]


def test_helm_lint_runs_before_the_upgrade_and_secrets_file_is_always_removed():
    names = [s.get("name", "") for s in steps(DEPLOY, "deploy")]
    assert next(i for i, n in enumerate(names) if n.startswith("Helm lint")) < next(
        i for i, n in enumerate(names) if n.startswith("Helm deploy")
    )
    last = steps(DEPLOY, "deploy")[-1]
    assert "rm -f pvh-secrets.json" in last["run"] and last["if"] == "always()"


def test_helm_upgrade_stays_atomic():
    deploy = next(s for s in steps(DEPLOY, "deploy") if s.get("name", "").startswith("Helm deploy"))
    assert "--atomic" in deploy["run"] and "--wait" in deploy["run"]
    assert "image.tag=${SHA}" in deploy["run"]


def test_kafka_tls_secrets_still_reach_the_values_file():
    text = (WF / "deploy.yml").read_text()
    for s in ("KAFKA_CA_PEM", "KAFKA_SERVICE_CERT", "KAFKA_SERVICE_KEY", "kafkaTlsSecrets"):
        assert s in text


def test_deploy_fails_early_with_missing_environment_configuration():
    build = next(
        s
        for s in steps(DEPLOY, "deploy")
        if s.get("name") == "Build Helm secrets values file (from GitHub secrets)"
    )
    run = build["run"]
    assert "missing = [name for name in required" in run
    assert "Missing required deployment configuration" in run
    assert "${{ inputs.environment }}" in run
    assert "KAFKA_BROKERS" in run and "KEYCLOAK_DB_HOST" in run
    assert "INGRESS_INBOUND_CIDRS" in run
    assert "ipaddress.ip_network" in run


# ------------------------------------------------------------ terraform.yml
def test_terraform_triggers_and_defaults():
    t = triggers(TERRAFORM)
    assert "pull_request" in t and "infra/terraform/**" in t["pull_request"]["paths"]
    assert t["workflow_dispatch"]["inputs"]["action"]["options"] == ["plan", "apply", "destroy"]
    assert "push" not in t
    assert TERRAFORM["permissions"] == {}


def test_terraform_state_is_never_written_by_two_runs_at_once():
    c = TERRAFORM["concurrency"]
    assert "cluster-state" in c["group"] and c["cancel-in-progress"] is False


def test_plan_is_read_only_and_fork_safe():
    job = TERRAFORM["jobs"]["plan"]
    assert "environment" not in job
    assert "head.repo.full_name == github.repository" in job["if"]
    runs = "\n".join(step_text(s) for s in job["steps"])
    assert "-lock=false" in runs
    assert "vars.AWS_TF_PLAN_ROLE" in str(job["steps"])
    assert "AWS_TF_APPLY_ROLE" not in str(job["steps"])


def test_plan_artifact_is_short_lived_and_only_for_apply_runs():
    up = next(s for s in steps(TERRAFORM, "plan") if "upload-artifact" in s.get("uses", ""))
    assert up["with"]["retention-days"] == 1
    assert "inputs.action == 'apply'" in up["if"]


@pytest.mark.parametrize("job", ["apply", "destroy"])
def test_apply_and_destroy_need_approval_main_and_the_apply_role(job):
    j = TERRAFORM["jobs"][job]
    assert j["environment"] == "infrastructure"
    assert "github.ref == 'refs/heads/main'" in j["if"]
    assert f"inputs.action == '{job}'" in j["if"]
    text = str(j["steps"])
    assert "vars.AWS_TF_APPLY_ROLE" in text and "AWS_TF_PLAN_ROLE" not in text


def test_apply_uses_the_saved_plan_not_a_fresh_auto_approved_one():
    apply = steps(TERRAFORM, "apply")
    run = "\n".join(step_text(s) for s in apply)
    assert "terraform apply -input=false tfplan" in run
    assert "-auto-approve" not in run
    assert TERRAFORM["jobs"]["apply"]["needs"] == "plan"


def test_destroy_tears_down_in_cluster_resources_before_the_vpc():
    names = [s.get("name", "") for s in steps(TERRAFORM, "destroy")]
    i_td = next(i for i, n in enumerate(names) if "Uninstall Helm" in n)
    i_wait = next(i for i, n in enumerate(names) if "load balancers" in n)
    i_destroy = names.index("terraform destroy")
    assert i_td < i_wait < i_destroy
    td = step_text(steps(TERRAFORM, "destroy")[i_td])
    assert "make vault-teardown keda-teardown" in td
    assert "exit 1" in td  # refuses to continue without kube access


def test_cluster_name_agrees_across_workflows_and_terraform():
    assert "CLUSTER_NAME: pvh-dev" in (WF / "terraform.yml").read_text()
    tfvars = (ROOT / "infra/terraform/cluster/envs/dev.tfvars").read_text()
    assert re.search(r'^environment\s*=\s*"dev"', tfvars, re.M)
    assert (
        'cluster_name    = "pvh-${var.environment}"'
        in (ROOT / "infra/terraform/cluster/vpc.tf").read_text()
    )


def test_terraform_validate_runs_without_credentials_for_both_stacks():
    job = TERRAFORM["jobs"]["validate"]
    run = "\n".join(step_text(s) for s in job["steps"])
    assert "init -backend=false" in run and "bootstrap cluster" in run
    assert "id-token" not in job["permissions"]


# ------------------------------------------------------------ ci.yml
def test_existing_ci_jobs_are_still_present():
    for j in (
        "lint",
        "dashboard-test",
        "test-unit",
        "test-unit-ingestion",
        "test-unit-vector-store",
        "test-unit-rag-engine",
        "test-unit-embedding-server",
        "test-integration",
        "e2e",
        "load-test",
        "security-scan",
    ):
        assert j in CI["jobs"], j


def test_publish_images_only_on_push_to_main_after_every_gate():
    job = CI["jobs"]["publish-images"]
    assert "github.event_name == 'push'" in job["if"] and "refs/heads/main" in job["if"]
    for need in (
        "lint",
        "test-unit",
        "test-integration",
        "security-scan",
        "helm-chart",
        "load-test",
    ):
        assert need in job["needs"], need
    assert "e2e" not in job["needs"]  # manual-only job
    assert job["permissions"] == {"id-token": "write", "contents": "read"}


def test_publish_images_is_idempotent_and_scans_before_pushing():
    job = CI["jobs"]["publish-images"]
    names = [s.get("name", "") for s in job["steps"]]
    assert "describe-images" in str(job["steps"])
    for key, label in (("api", "api"), ("workers", "workers")):
        i_scan = next(i for i, n in enumerate(names) if n.startswith(f"Trivy scan {label}"))
        i_push = next(i for i, n in enumerate(names) if n == f"Push {label} image")
        assert i_scan < i_push
        for n in (f"Build {label} image", f"Push {label} image"):
            step = job["steps"][names.index(n)]
            assert step["if"] == f"steps.exists.outputs.{key} != 'true'"
    assert "vars.AWS_IMAGE_PUBLISH_ROLE" in str(job["steps"])
    assert "AWS_DEPLOY_ROLE" not in str(job["steps"])


def test_helm_chart_job_runs_real_helm_for_every_env_and_the_tls_fqdn_variant():
    job = CI["jobs"]["helm-chart"]
    run = "\n".join(step_text(s) for s in job["steps"])
    assert "helm lint infra/helm/pvh-app" in run and "helm template pvh-app" in run
    assert "for env in dev staging prod" in run
    assert "sample-values-tls-fqdn.json" in run
    assert "pytest infra/helm/tests infra/terraform/tests" in run


# ------------------------------------------------------------ test helper
def test_render_helper_ignores_a_real_helm_binary(monkeypatch):
    """Regression (12.7): with `helm` on PATH every render test used to error."""
    monkeypatch.setattr(
        cr.shutil, "which", lambda name: "/usr/bin/helm" if name == "helm" else None
    )
    assert cr.available() is False  # depends on Go only
    monkeypatch.setattr(cr.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert cr.available() is True
    assert 'RenderError("real helm present' not in (cr.HERE / "chart_render.py").read_text()


def test_sample_values_are_json_serialisable_for_ci():
    import json

    json.dumps(cr.SAMPLE)
    assert shutil is not None
