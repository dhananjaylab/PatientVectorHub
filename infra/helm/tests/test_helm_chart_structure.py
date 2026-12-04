"""Structural tests for the pvh-app Helm chart (Stage 12.2).

No `helm` binary is available in the environments this was built in, so
these do NOT render the chart. They statically check the properties that
have actually gone wrong on this project: values schema drift (the old
placeholder values/*.yaml), label/selector mismatches with the inherited
NetworkPolicies, namespace mismatches with Terraform, Go-template block
balance, and bundled-script drift. `make helm-lint` / `helm template`
remain the authoritative check wherever helm is installed.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

HELM_DIR = Path(__file__).resolve().parents[1]
CHART = HELM_DIR / "pvh-app"
TEMPLATES = CHART / "templates"
VALUES_DIR = HELM_DIR / "values"
REPO_ROOT = HELM_DIR.parents[1]

WORKLOADS = ["api-gateway", "celery-worker", "celery-beat", "kafka-consumer"]


def _load(path: Path):
    return yaml.safe_load(path.read_text())


BASE_VALUES = _load(CHART / "values.yaml")


def _leaf_paths(d, prefix=()):
    for k, v in d.items():
        if isinstance(v, dict) and v:
            yield from _leaf_paths(v, prefix + (k,))
        else:
            yield prefix + (k,)


def _resolve(d, path):
    for p in path:
        if not isinstance(d, dict) or p not in d:
            return False
        d = d[p]
    return True


def test_chart_yaml_basics():
    c = _load(CHART / "Chart.yaml")
    assert c["apiVersion"] == "v2"
    assert c["name"] == "pvh-app"
    assert c["type"] == "application"


@pytest.mark.parametrize("name", ["dev", "staging", "prod"])
def test_env_values_exist_and_match_base_schema(name):
    """Regression guard: the pre-12.2 placeholder values used
    image.registry / replicaCount.* / resources.api, none of which the
    chart reads. Every key in an env file must exist in values.yaml."""
    f = VALUES_DIR / f"{name}.yaml"
    assert f.exists(), f"Makefile references {f} but it is missing"
    vals = _load(f)
    for path in _leaf_paths(vals):
        assert _resolve(BASE_VALUES, path), (
            f"{name}.yaml sets {'.'.join(path)} which is not in values.yaml"
        )
    assert "replicaCount" not in vals


def test_values_env_names_are_distinct():
    envs = {
        n: _load(VALUES_DIR / f"{n}.yaml")["env"]["ENVIRONMENT"] for n in ["dev", "staging", "prod"]
    }
    assert envs == {"dev": "development", "staging": "staging", "prod": "production"}


def test_secrets_ship_empty():
    """No real secret material may ever be committed in values.yaml."""
    for k, v in BASE_VALUES["secrets"].items():
        assert v == "", f"secrets.{k} must default to empty"


def _template_files():
    return sorted(p for p in TEMPLATES.iterdir() if p.suffix in {".yaml", ".tpl"})


@pytest.mark.parametrize("path", _template_files(), ids=lambda p: p.name)
def test_go_template_blocks_balanced(path):
    text = path.read_text()
    # drop comments
    text = re.sub(r"\{\{-?\s*/\*.*?\*/\s*-?\}\}", "", text, flags=re.S)
    opens = len(re.findall(r"\{\{-?\s*(?:if|range|with|define)\b", text))
    ends = len(re.findall(r"\{\{-?\s*end\b", text))
    assert opens == ends, f"{path.name}: {opens} openers vs {ends} end"


def test_all_values_references_resolve():
    refs = set()
    for p in _template_files():
        for m in re.finditer(r"\.Values\.([A-Za-z0-9_.]+)", p.read_text()):
            refs.add(m.group(1).rstrip("."))
    missing = [r for r in sorted(refs) if not _resolve(BASE_VALUES, r.split("."))]
    assert not missing, f"templates reference undefined values: {missing}"


def test_no_hardcoded_namespace_in_templates():
    for p in _template_files():
        text = p.read_text()
        for m in re.finditer(r"^\s*namespace:\s*(.+)$", text, flags=re.M):
            assert "Release.Namespace" in m.group(1), f"{p.name}: hardcoded namespace {m.group(1)}"


def test_deploy_targets_use_namespace_pvh():
    """Terraform pod_identity.tf and the inherited NetworkPolicies are
    hardcoded to namespace pvh; the Stage 12.1 Makefile used pvh-app."""
    mk = (REPO_ROOT / "Makefile").read_text() if (REPO_ROOT / "Makefile").exists() else None
    if mk is None:
        pytest.skip("Makefile not present in this tree")
    assert "--namespace pvh-app" not in mk
    assert mk.count("--namespace pvh ") >= 3


def test_deploy_targets_do_not_reference_missing_terraform_envs():
    mk = (REPO_ROOT / "Makefile").read_text() if (REPO_ROOT / "Makefile").exists() else None
    if mk is None:
        pytest.skip("Makefile not present in this tree")
    assert "backend-$(ENV)" not in mk
    assert "ENV=staging terraform" not in mk


@pytest.mark.parametrize("component", WORKLOADS)
def test_workload_selector_labels_use_component_name(component):
    """NetworkPolicies key on app.kubernetes.io/name; Deployments must use
    the identical component string."""
    dep = next(p for p in _template_files() if p.name == f"deployment-{component}.yaml")
    assert f'"component" "{component}"' in dep.read_text()
    np_text = (TEMPLATES / "networkpolicy-app-egress.yaml").read_text()
    assert f"app.kubernetes.io/name: {component}" in np_text


def test_networkpolicy_selectors_only_use_known_components():
    known = set(WORKLOADS) | {
        # Stage 12.4: hook-Job pod labels
        "db-migrate",
        "weaviate-schema-setup",
        "qdrant-schema-setup",
        "vault-bootstrap",
        "pvh-seed-job",
        # Stage 12.6: KEDA operator (namespace `keda`) reaching Redis
        "keda-operator",
        "postgres",
        "redis",
        "weaviate",
        "qdrant",
        "vault",
        "kafka",
        "keycloak",
        "jaeger",
        "prometheus",
        "ingress-nginx",
    }
    for p in _template_files():
        if not p.name.startswith("networkpolicy"):
            continue
        for m in re.finditer(r"app\.kubernetes\.io/name:\s*(\S+)", p.read_text()):
            assert m.group(1) in known, f"{p.name}: unknown component {m.group(1)}"


def test_celery_beat_is_singleton_recreate():
    t = (TEMPLATES / "deployment-celery-beat.yaml").read_text()
    assert re.search(r"^\s*replicas:\s*1\s*$", t, flags=re.M)
    assert "type: Recreate" in t
    assert "HorizontalPodAutoscaler" not in t


def test_metrics_ports_match_networkpolicies():
    ports = {"celery-worker": 9101, "kafka-consumer": 9102, "celery-beat": 9103}
    for comp, port in ports.items():
        assert f"containerPort: {port}" in (TEMPLATES / f"deployment-{comp}.yaml").read_text()
        assert f"port: {port}" in (TEMPLATES / "networkpolicy-app-egress.yaml").read_text()


def test_probes_match_api_gateway_health_routes():
    p = BASE_VALUES["apiGateway"]
    assert p["livenessProbe"]["path"] == "/health"
    assert p["readinessProbe"]["path"] == "/ready"


def test_setup_jobs_are_helm_hooks():
    for f in [
        "job-db-migrate.yaml",
        "job-weaviate-schema-setup.yaml",
        "job-qdrant-schema-setup.yaml",
    ]:
        t = (TEMPLATES / f).read_text()
        assert '"helm.sh/hook": pre-install,pre-upgrade' in t
        assert "before-hook-creation" in t


def test_qdrant_schema_job_off_by_default():
    # Stage 12.5: Qdrant is only the DR store.
    assert BASE_VALUES["jobs"]["qdrantSchemaSetup"]["enabled"] is False
    assert "keycloakRealmImport" not in BASE_VALUES["jobs"]


def test_dev_topology_policies_off_by_default():
    assert BASE_VALUES["networkPolicies"]["devTopologyPolicies"]["enabled"] is False


def test_phi_flags_default_false():
    assert BASE_VALUES["env"]["ALLOW_REAL_PHI"] == "false"
    assert BASE_VALUES["env"]["PHI_BAA_ACKNOWLEDGED"] == "false"


def test_production_default_environment_keeps_mock_guard_active():
    assert BASE_VALUES["env"]["ENVIRONMENT"] == "production"
    assert BASE_VALUES["env"]["EMBEDDING_PROVIDER"] != "mock"


@pytest.mark.parametrize(
    "bundled,source",
    [
        ("setup_weaviate_schema.py", "vector-store/scripts/setup_weaviate_schema.py"),
        ("setup_qdrant_schema.py", "vector-store/scripts/setup_qdrant_schema.py"),
        ("realm.json", "infra/keycloak/realm.json"),
    ],
)
def test_bundled_files_match_source(bundled, source):
    src = REPO_ROOT / source
    if not src.exists():
        pytest.skip(f"{source} not present in this tree")
    assert (CHART / "files" / bundled).read_text() == src.read_text(), (
        f"files/{bundled} drifted from {source}; re-copy it"
    )


def test_ingress_disabled_by_default():
    assert BASE_VALUES["ingress"]["enabled"] is False


def test_image_contract_matches_deploy_workflow():
    """deploy.yml builds $ECR/pvh-api and $ECR/pvh-workers and passes
    --set image.registry / image.tag; the chart must consume those."""
    img = BASE_VALUES["image"]
    assert "registry" in img and "tag" in img
    assert img["apiGatewayRepository"] == "pvh-api"
    assert img["ingestionRepository"] == "pvh-workers"


def test_redis_deployed_in_cluster_with_networkpolicy_labels():
    t = (TEMPLATES / "redis.yaml").read_text()
    assert '"component" "redis"' in t
    assert "name: redis" in t  # Service name used by REDIS_URL default
    assert BASE_VALUES["redis"]["enabled"] is True
    assert "global.namespace" not in t


def test_deploy_workflow_patch_fixes_namespace():
    patch = HELM_DIR.parents[0] / "patches" / "deploy.yml.helm-namespace.patch"
    if not patch.exists():
        patch = REPO_ROOT / "patches" / "deploy.yml.helm-namespace.patch"
    if not patch.exists():
        pytest.skip("patch file not present in this tree")
    t = patch.read_text()
    assert "+            --namespace pvh \\" in t
    assert "-            --namespace pvh-app" in t


def test_every_runasnonroot_pod_pins_numeric_uid():
    """Dockerfiles use `USER pvhuser` (non-numeric): runAsNonRoot alone
    fails at admission. Every template that sets it must also set runAsUser."""
    assert isinstance(BASE_VALUES["runAsUser"], int) and BASE_VALUES["runAsUser"] > 0
    for p in _template_files():
        t = p.read_text()
        assert t.count("runAsNonRoot: true") == t.count("runAsUser: {{ .Values.runAsUser }}"), (
            p.name
        )


# ── Stage 12.3: ingress (EKS Auto Mode ALB) ──────────────────────────────


def _code(path):
    """Template text with YAML comment lines removed (comments may name
    the things we forbid in order to explain why)."""
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_ingress_uses_auto_mode_alb_api_groups():
    t = _code(TEMPLATES / "ingressclass.yaml")
    assert "apiVersion: eks.amazonaws.com/v1" in t  # not elbv2.k8s.aws/v1beta1
    assert "kind: IngressClassParams" in t
    assert "controller: eks.amazonaws.com/alb" in t
    assert "certificateARNs" in t and "certificateArn:" not in t
    assert "inboundCIDRs" in t
    assert "elbv2.k8s.aws" not in t


def test_ingress_uses_class_name_not_legacy_annotation():
    t = _code(TEMPLATES / "ingress.yaml")
    assert "ingressClassName:" in t
    assert "kubernetes.io/ingress.class" not in t
    assert "group.name" not in t  # unsupported on Auto Mode


def test_ingress_guards_prevent_phi_or_open_http():
    t = (TEMPLATES / "ingressclass.yaml").read_text()
    assert t.count("{{- fail") == 3
    assert "ALLOW_REAL_PHI" in t
    assert "0.0.0.0/0" in t
    assert "inboundCidrs" in t


def test_ingress_defaults():
    ing = BASE_VALUES["ingress"]
    assert ing["enabled"] is False
    assert ing["certificateArns"] == [] and ing["inboundCidrs"] == []
    assert ing["scheme"] in {"internet-facing", "internal"}
    assert ing["healthCheckPath"] == "/health"


def test_prod_shape_never_enables_http_only_ingress():
    prod = _load(VALUES_DIR / "prod.yaml")
    assert not prod.get("ingress", {}).get("enabled", False)


def test_alb_source_cidr_matches_terraform_vpc_cidr_default():
    tf = REPO_ROOT / "infra/terraform/cluster/variables.tf"
    if not tf.exists():
        pytest.skip("terraform not in tree")
    m = re.search(r'variable "vpc_cidr".*?default\s*=\s*"([^"]+)"', tf.read_text(), re.S)
    assert m and BASE_VALUES["ingress"]["sourceCidr"] == m.group(1)


def test_api_gateway_policy_admits_alb_not_ingress_nginx():
    t = (TEMPLATES / "networkpolicy-app-egress.yaml").read_text()
    assert "ingress.sourceCidr" in t
    assert not re.search(r"app\.kubernetes\.io/name:\s*ingress-nginx", t)


def test_ingress_nginx_not_referenced_by_chart_selectors():
    for p in _template_files():
        assert not re.search(r"app\.kubernetes\.io/name:\s*ingress-nginx", p.read_text()), p.name


def test_makefile_has_ingress_hostname_target():
    mk = REPO_ROOT / "Makefile"
    if not mk.exists():
        pytest.skip("Makefile not present")
    t = mk.read_text()
    assert "ingress-hostname:" in t and "get ingress pvh-app-api-gateway" in t

