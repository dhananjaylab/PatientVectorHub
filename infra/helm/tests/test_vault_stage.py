"""Stage 12.4 tests: Vault release values, guard, wiring, hook ordering.
Static only (no helm binary) — `helm lint/template` remain authoritative."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

HELM = Path(__file__).resolve().parents[1]
CHART = HELM / "pvh-app"
T = CHART / "templates"
ROOT = HELM.parents[1]
VAULT_VALUES = yaml.safe_load((HELM / "values" / "vault.yaml").read_text())
BASE = yaml.safe_load((CHART / "values.yaml").read_text())


def code(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_vault_chart_values_pin_1_21():
    assert VAULT_VALUES["server"]["image"]["tag"].startswith("1.21.")


def test_vault_sa_name_matches_terraform_pod_identity():
    tf = (ROOT / "infra/terraform/cluster/pod_identity.tf").read_text()
    block = tf[tf.index('"aws_eks_pod_identity_association" "vault"') :]
    sa = re.search(r'service_account\s*=\s*"([^"]+)"', block).group(1)
    ns = re.search(r'namespace\s*=\s*"([^"]+)"', block).group(1)
    assert VAULT_VALUES["server"]["serviceAccount"]["name"] == sa == "vault"
    assert ns == "pvh"


def test_vault_seal_is_awskms_and_storage_class_exists():
    cfg = VAULT_VALUES["server"]["standalone"]["config"]
    assert 'seal "awskms"' in cfg
    sc = yaml.safe_load((ROOT / "infra/k8s/storageclass-pvh-gp3.yaml").read_text())
    assert VAULT_VALUES["server"]["dataStorage"]["storageClass"] == sc["metadata"]["name"]
    assert sc["provisioner"] == "ebs.csi.eks.amazonaws.com"
    assert sc["reclaimPolicy"] == "Delete"


def test_vault_install_secrets_not_in_values():
    assert VAULT_VALUES["server"]["extraEnvironmentVars"] == {}


def test_makefile_vault_wiring():
    mk = (ROOT / "Makefile").read_text()
    assert "vault_unseal_kms_key_arn" in mk
    assert "--version $(VAULT_CHART_VERSION)" in mk
    # PVC teardown must precede terraform destroy
    assert re.search(r"^terraform-destroy:\s*vault-teardown", mk, re.M)
    assert re.search(r"deploy-dev:\n\t\$\(MAKE\) terraform-apply\n\t\$\(MAKE\) vault-install", mk)
    assert "delete pvc" in mk


def test_deploy_workflow_installs_vault_before_app():
    wf = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert wf.index("Install Vault") < wf.index("Helm deploy (atomic")
    yaml.safe_load(wf)


def test_guard_fails_for_real_phi_with_ephemeral_vault():
    g = code(T / "vault-guard.yaml")
    assert "fail" in g and "ALLOW_REAL_PHI" in g and ".Values.vault.ephemeral" in g
    assert BASE["vault"]["ephemeral"] is True
    assert BASE["env"]["ALLOW_REAL_PHI"] == "false"


def test_env_files_do_not_disable_ephemeral_guard():
    for n in ["dev", "staging", "prod"]:
        v = yaml.safe_load((HELM / "values" / f"{n}.yaml").read_text())
        assert v.get("vault", {}).get("ephemeral", True) is True


def test_token_secret_is_last_and_optional_in_envfrom():
    h = (T / "_helpers.tpl").read_text()
    seg = h[h.index('define "pvh-app.envFrom"') : h.index('define "pvh-app.vaultTokenSecretName"')]
    assert seg.index("-secrets") < seg.index("vaultTokenSecretName")
    assert "optional: true" in seg


def test_configmap_sets_vault_addr_and_key_once():
    cm = code(T / "configmap.yaml")
    assert cm.count("VAULT_ADDR:") == 1 and cm.count("VAULT_TRANSIT_KEY:") == 1
    assert "VAULT_ADDR" not in BASE["env"] and "VAULT_TRANSIT_KEY" not in BASE["env"]
    assert BASE["vault"]["address"] == "http://vault:8200"  # Service of release `vault`


def _hooks(text):
    return re.findall(r'"helm.sh/hook":\s*pre-install,pre-upgrade', text)


@pytest.mark.parametrize("f", ["configmap.yaml", "secret.yaml", "serviceaccount.yaml"])
def test_shared_resources_are_hooks_so_setup_jobs_can_use_them(f):
    t = (T / f).read_text()
    assert _hooks(t) and '"helm.sh/hook-weight": "-100"' in t


def test_job_script_configmaps_are_hooks_before_their_jobs():
    for f in [
        "job-weaviate-schema-setup.yaml",
        "job-qdrant-schema-setup.yaml",
        "job-vault-bootstrap.yaml",
    ]:
        t = (T / f).read_text()
        assert len(_hooks(t)) >= 2, f


def test_vault_bootstrap_job_ordering_and_hygiene():
    j = code(T / "job-vault-bootstrap.yaml")
    assert BASE["jobs"]["vaultBootstrap"]["hookWeight"] < BASE["jobs"]["dbMigrate"]["hookWeight"]
    assert "envFrom" not in j  # must not receive app secrets
    assert j.count("runAsNonRoot: true") == j.count("runAsUser: {{ .Values.runAsUser }}") == 1
    assert "app.kubernetes.io/name: vault-bootstrap" in j
    assert "Release.Namespace" in j


def test_rbac_limits_secret_access_to_named_secrets():
    j = code(T / "job-vault-bootstrap.yaml")
    assert "resourceNames" in j and 'verbs: ["create"]' in j
    assert "delete" not in j.split("rules:")[1].split("---")[0]


def test_network_policy_vault_allows_kms_pod_identity_and_clients():
    n = code(T / "networkpolicy-vault.yaml")
    assert "169.254.170.23/32" in n
    for who in ["api-gateway", "vault-bootstrap"]:
        assert f"app.kubernetes.io/name: {who}" in n
    assert "port: 8200" in n and "port: 443" in n


def test_standalone_vault_network_policy_is_applied_before_vault():
    policy = yaml.safe_load(
        (ROOT / "infra/k8s/network-policies/12-vault.yaml").read_text()
    )
    assert policy["spec"]["policyTypes"] == ["Ingress", "Egress"]
    egress = policy["spec"]["egress"]
    assert {"cidr": "169.254.170.23/32"} in [
        rule["to"][0]["ipBlock"] for rule in egress
    ]
    assert {"protocol": "TCP", "port": 80} in [
        port for rule in egress for port in rule["ports"]
    ]
    wf = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert wf.index("network-policies/12-vault.yaml") < wf.index("helm upgrade --install vault")


def test_job_pods_have_distinct_name_labels_not_api_gateway():
    for f, name in [
        ("job-db-migrate.yaml", "db-migrate"),
        ("job-weaviate-schema-setup.yaml", "weaviate-schema-setup"),
        ("job-qdrant-schema-setup.yaml", "qdrant-schema-setup"),
    ]:
        t = code(T / f)
        assert f"app.kubernetes.io/name: {name}" in t
        assert "app.kubernetes.io/name: api-gateway" not in t
