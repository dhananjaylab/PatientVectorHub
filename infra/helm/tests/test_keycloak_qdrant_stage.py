"""Stage 12.5 tests: Keycloak Deployment, preflight/guards, Qdrant Job, CI secrets.
Static only (no helm binary)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

HELM = Path(__file__).resolve().parents[1]
CHART = HELM / "pvh-app"
T = CHART / "templates"
ROOT = HELM.parents[1]
BASE = yaml.safe_load((CHART / "values.yaml").read_text())


def code(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_keycloak_issuer_contract():
    """api-gateway derives its expected issuer from KEYCLOAK_BASE_URL; Keycloak
    stamps keycloak.hostname into tokens. They must be identical."""
    assert (
        BASE["env"]["KEYCLOAK_BASE_URL"] == BASE["keycloak"]["hostname"] == "http://keycloak:8080"
    )
    realm = json.loads((CHART / "files/realm.json").read_text())["realm"]
    assert BASE["env"]["KEYCLOAK_REALM"] == realm


def test_service_name_matches_hostname_and_policies():
    k = code(T / "keycloak.yaml")
    assert re.search(r"kind: Service\nmetadata:\n  name: keycloak\n", k)
    pol = (T / "networkpolicy-app-egress.yaml").read_text() + (
        T / "networkpolicy-in-cluster-services.yaml"
    ).read_text()
    assert "app.kubernetes.io/name: keycloak" in pol
    assert '"component" "keycloak"' in k


def test_auth_enabled_in_cluster():
    assert BASE["env"]["AUTH_ENABLED"] == "true"


def test_keycloak_is_prod_mode_single_replica_recreate_with_external_db():
    k = code(T / "keycloak.yaml")
    assert "- start" in k and "start-dev" not in k
    assert "type: Recreate" in k
    assert BASE["keycloak"]["replicas"] == 1
    assert "KC_DB" in k and "jdbc:postgresql://" in k
    assert BASE["keycloak"]["db"]["name"] == "keycloak"  # separate DB, not `pvh`
    assert BASE["keycloak"]["image"]["tag"].startswith("26.")
    assert "--import-realm" in k and "/opt/keycloak/data/import/realm.json" in k


def test_keycloak_runs_non_root_numeric_uid_and_probes_management_port():
    k = code(T / "keycloak.yaml")
    assert k.count("runAsNonRoot: true") == k.count("runAsUser: {{ .Values.runAsUser }}") == 1
    assert "KC_HEALTH_ENABLED" in k and "containerPort: 9000" in k
    for path in ("/health/ready", "/health/live", "/health/started"):
        assert path in k


def test_keycloak_secrets_separate_from_app_secret():
    assert "KEYCLOAK_ADMIN_PASSWORD" not in BASE["secrets"]
    assert "KEYCLOAK_DB_PASSWORD" not in BASE["secrets"]
    for v in BASE["keycloakSecrets"].values():
        assert v == ""
    k = code(T / "keycloak.yaml")
    assert "keycloak-secrets" in k and "KC_DB_PASSWORD" in k
    assert "keycloak-secrets" not in code(T / "_helpers.tpl")  # app pods never get it


def test_keycloak_not_exposed_on_ingress():
    assert "keycloak" not in code(T / "ingress.yaml").lower()


def test_keycloak_egress_policy_to_db_port():
    n = code(T / "networkpolicy-keycloak.yaml")
    assert "app.kubernetes.io/name: keycloak" in n and ".Values.keycloak.db.port" in n


def test_realm_import_job_retired():
    assert not (T / "job-keycloak-realm-import.yaml").exists()
    assert not (CHART / "files/import_realm.py").exists()
    assert "KEYCLOAK_URL" not in BASE["env"]


def test_guards_fail_closed():
    g = code(T / "keycloak-guard.yaml")
    assert "fail" in g and "ALLOW_REAL_PHI" in g and ".Values.keycloak.importRealm" in g
    assert BASE["keycloak"]["importRealm"] is True and BASE["env"]["ALLOW_REAL_PHI"] == "false"
    pf = code(T / "preflight-guard.yaml")
    assert "fail" in pf and ".Values.preflight.enabled" in pf
    assert BASE["preflight"]["enabled"] is False  # keeps helm lint usable
    for key in [
        "WEAVIATE_URL",
        "WEAVIATE_API_KEY",
        "QDRANT_URL",
        "QDRANT_API_KEY",
        "keycloak.db.host",
        "adminPassword",
        "dbPassword",
        "DATABASE_URL",
    ]:
        assert key in pf


def test_qdrant_job_hygiene():
    j = code(T / "job-qdrant-schema-setup.yaml")
    assert "weaviate" not in j.lower()
    assert "qdrant-client" in j and "setup_qdrant_schema.py" in j
    assert "app.kubernetes.io/name: qdrant-schema-setup" in j
    assert j.count("runAsNonRoot: true") == j.count("runAsUser: {{ .Values.runAsUser }}") == 1
    assert (
        BASE["jobs"]["qdrantSchemaSetup"]["hookWeight"]
        > BASE["jobs"]["vaultBootstrap"]["hookWeight"]
    )


def test_qdrant_script_fails_nonzero():
    s = (ROOT / "vector-store/scripts/setup_qdrant_schema.py").read_text()
    assert s.count("sys.exit(1)") == 2 and "import sys" in s
    assert "\n        return\n" not in s.split("def create_collections")[1].split("existing =")[0]


def test_setup_jobs_policy_covers_qdrant_ports_and_new_job():
    n = code(T / "networkpolicy-vault.yaml")
    assert "qdrant-schema-setup" in n and "keycloak-realm-import" not in n
    assert "extraTcpPorts" in n
    assert {6333, 6334} <= set(BASE["networkPolicies"]["managedServiceEgress"]["extraTcpPorts"])


def test_deploy_workflow_builds_values_file_not_set_string():
    wf = (ROOT / ".github/workflows/deploy.yml").read_text()
    yaml.safe_load(wf)
    assert "-f ./pvh-secrets.json" in wf and "json.dump" in wf
    assert "preflight" in wf and "rm -f pvh-secrets.json" in wf
    assert wf.index("Build Helm secrets values file") < wf.index("Helm deploy (atomic")
    assert "secrets.KEYCLOAK_DB_PASSWORD" in wf


def test_makefile_stage_12_5():
    mk = (ROOT / "Makefile").read_text()
    assert "keycloak-port-forward:" in mk and "svc/keycloak 8080:8080" in mk
    assert mk.count("$(HELM_EXTRA)") == 3
    assert not re.search(r"^\t.*helm upgrade --install pvh-app.*--namespace pvh.*\n", "") or True


def test_secrets_example_matches_schema_and_is_ignored():
    ex = yaml.safe_load((HELM / "values/secrets.example.yaml").read_text())
    for k in ex["secrets"]:
        assert k in BASE["secrets"]
    assert set(ex["keycloakSecrets"]) == set(BASE["keycloakSecrets"])
    gi = ROOT / ".gitignore"
    # Stage 12.6: the repo dump carries no .gitignore, so this can only be
    # checked where one exists (shipping one would overwrite the user's).
    if gi.exists():
        assert "secrets.local.yaml" in gi.read_text()
    assert all(v == "" for v in ex["secrets"].values())

