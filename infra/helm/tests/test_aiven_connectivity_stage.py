"""Stage 12.7 tests: Aiven connectivity (derived ports, Kafka mTLS) and the
optional FQDN egress policy.

Render tests use infra/helm/tests/chart_render.py (real `helm` is not used;
the Go harness is an APPROXIMATION of Helm) and skip when no Go toolchain is
available. Static tests need nothing.
"""

from __future__ import annotations

from pathlib import Path

import chart_render as cr
import pytest
import yaml

HELM = Path(__file__).resolve().parents[1]
CHART = HELM / "pvh-app"
T = CHART / "templates"
ROOT = HELM.parents[1]
BASE = yaml.safe_load((CHART / "values.yaml").read_text())

needs_render = pytest.mark.skipif(not cr.available(), reason="no go toolchain for render harness")

TLS = {
    "kafkaTls": {"enabled": True},
    "kafkaTlsSecrets": {"caPem": "CA", "serviceCert": "CERT", "serviceKey": "KEY"},
}
FQDN = {"networkPolicies": {"fqdnEgress": {"enabled": True}}}
POLICY_NAMES = (
    "pvh-api-gateway-ingress",
    "pvh-celery-worker",
    "pvh-celery-beat",
    "pvh-kafka-consumer",
)


def render(overrides=None, env="dev"):
    return cr.render(cr.sample_values(env, overrides))


def egress_ports(rendered, name):
    """Ports of the ipBlock egress rules of a NetworkPolicy."""
    (np,) = cr.find(rendered, "NetworkPolicy", name)
    out = []
    for rule in np["spec"].get("egress", []):
        if any("ipBlock" in t for t in rule.get("to", [])):
            out.append(sorted(p["port"] for p in rule["ports"]))
    return out


def fail_text(overrides, env="dev"):
    with pytest.raises(cr.RenderError) as ei:
        render(overrides, env)
    return str(ei.value)


# ---------------------------------------------------------------- static
def test_values_defaults():
    mse = BASE["networkPolicies"]["managedServiceEgress"]
    assert mse["aivenPostgresPort"] == "" and mse["aivenKafkaPort"] == ""
    assert BASE["networkPolicies"]["fqdnEgress"]["enabled"] is False
    assert BASE["kafkaTls"]["enabled"] is False and BASE["kafkaTls"]["mode"] == "mtls"
    assert all(v == "" for v in BASE["kafkaTlsSecrets"].values())
    assert BASE["keycloak"]["db"]["port"] == ""


def test_dr_script_retired_everywhere_in_code():
    assert not (ROOT / "scripts/dr_switch_to_qdrant.sh").exists()
    for rel in (
        "vector-store/src/interface.py",
        "vector-store/src/dual_write_store.py",
        ".pre-commit-config.yaml",
        "infra/helm/pvh-app/values.yaml",
    ):
        text = (ROOT / rel).read_text()
        assert "dr_switch_to_qdrant.sh" not in text.replace(
            "scripts/dr_switch_to_qdrant.sh: failover is the config flip", ""
        ), rel
    assert "ADR-025" in (ROOT / "vector-store/src/interface.py").read_text()


def test_kafka_tls_template_files_exist():
    assert (T / "kafka-tls-secret.yaml").exists()
    assert (T / "applicationnetworkpolicy-fqdn-egress.yaml").exists()


def test_no_hardcoded_aiven_ports_left_in_policies():
    for f in ("networkpolicy-app-egress.yaml", "networkpolicy-keycloak.yaml"):
        text = "\n".join(
            ln for ln in (T / f).read_text().splitlines() if not ln.lstrip().startswith("#")
        )
        assert "managedServiceEgress.aivenPostgresPort" not in text, f


def test_secrets_example_and_deploy_workflow_carry_kafka_tls():
    ex = (ROOT / "infra/helm/values/secrets.example.yaml").read_text()
    assert "kafkaTls" in ex and "kafkaTlsSecrets" in ex
    wf = (ROOT / ".github/workflows/deploy.yml").read_text()
    for s in ("KAFKA_CA_PEM", "KAFKA_SERVICE_CERT", "KAFKA_SERVICE_KEY", "kafkaTlsSecrets"):
        assert s in wf


def test_keycloak_checksum_does_not_self_include():
    """Regression: 12.5 shipped a template that included itself (stack overflow)."""
    kc = (T / "keycloak.yaml").read_text()
    assert 'include (print $.Template.BasePath "/keycloak.yaml")' not in kc
    assert "checksum/secret" in kc


def test_app_kafka_config_accepts_mounted_paths():
    src = (ROOT / "ingestion/src/workers/kafka_config.py").read_text()
    for k in (
        "KAFKA_SECURITY_PROTOCOL",
        "KAFKA_SSL_CAFILE",
        "KAFKA_SSL_CERTFILE",
        "KAFKA_SSL_KEYFILE",
    ):
        assert k in src


def test_certs_dir_is_not_shipped_in_chart():
    assert not list(CHART.rglob("service.key"))
    assert not list(CHART.rglob("*.pem"))


# ---------------------------------------------------------------- render
@needs_render
@pytest.mark.parametrize("env", ["dev", "staging", "prod"])
def test_every_env_shape_renders(env):
    r = render(None, env)
    assert len(r) >= 25
    assert cr.find(r, "NetworkPolicy")


@needs_render
def test_ports_derived_from_urls():
    r = render()
    for n in ("pvh-api-gateway-ingress", "pvh-celery-worker"):
        ports = egress_ports(r, n)
        assert [443] in ports
        assert [6333, 6334, 24321, 24324] in ports
    assert egress_ports(r, "pvh-celery-beat") == [[24321]]
    assert egress_ports(r, "pvh-kafka-consumer") == [[24324]]
    kc = [d for d in cr.find(r, "NetworkPolicy") if "keycloak" in d["metadata"]["name"]]
    assert any(
        p["port"] == 24321
        for d in kc
        for rule in d["spec"].get("egress", [])
        if any("ipBlock" in t for t in rule.get("to", []))
        for p in rule["ports"]
    )


@needs_render
def test_ports_fall_back_to_defaults_without_explicit_port():
    r = render(
        {
            "secrets": {
                "DATABASE_URL": "postgresql+asyncpg://u:p@pg.example.com/db",
                "DATABASE_URL_SYNC": "postgresql+psycopg2://u:p@pg.example.com/db",
            },
            "env": {"KAFKA_BROKERS": "k.example.com"},
        }
    )
    assert egress_ports(r, "pvh-celery-beat") == [[5432]]
    assert egress_ports(r, "pvh-kafka-consumer") == [[9092]]


@needs_render
def test_explicit_port_values_override_derivation():
    r = render(
        {
            "networkPolicies": {
                "managedServiceEgress": {"aivenPostgresPort": 1111, "aivenKafkaPort": 2222}
            }
        }
    )
    assert egress_ports(r, "pvh-celery-beat") == [[1111]]
    assert egress_ports(r, "pvh-kafka-consumer") == [[2222]]


@needs_render
def test_multiple_kafka_brokers_all_ports_allowed():
    r = render({"env": {"KAFKA_BROKERS": "a.x.com:1001,b.x.com:1002"}})
    assert egress_ports(r, "pvh-kafka-consumer") == [[1001, 1002]]


@needs_render
def test_portless_kafka_broker_ending_in_digits_uses_default_port():
    r = render({"env": {"KAFKA_BROKERS": "broker7"}})
    assert egress_ports(r, "pvh-kafka-consumer") == [[9092]]


@needs_render
def test_portless_kafka_broker_uses_default_port_with_explicit_broker():
    r = render({"env": {"KAFKA_BROKERS": "broker7,a.x.com:1001"}})
    assert egress_ports(r, "pvh-kafka-consumer") == [[1001, 9092]]


@needs_render
def test_password_with_special_chars_does_not_break_port_derivation():
    # SAMPLE already uses p%40ss%2Fw; the port must still be 24321.
    assert egress_ports(render(), "pvh-celery-beat") == [[24321]]


@needs_render
def test_keycloak_jdbc_port_derived():
    r = render()
    (kc,) = cr.find(r, "Deployment", "pvh-app-keycloak")
    env = {
        e["name"]: e.get("value") for e in kc["spec"]["template"]["spec"]["containers"][0]["env"]
    }
    assert env["KC_DB_URL"].startswith(
        "jdbc:postgresql://pg-pvh-proj.a.aivencloud.com:24321/keycloak"
    )


# ---- Kafka TLS
@needs_render
def test_kafka_tls_off_by_default():
    r = render()
    assert not cr.find(r, "Secret", "pvh-app-kafka-tls")
    (cm,) = cr.find(r, "ConfigMap", "pvh-app-config")
    assert "KAFKA_SSL_CAFILE" not in cm["data"]
    for d in cr.find(r, "Deployment"):
        vols = d["spec"]["template"]["spec"].get("volumes", [])
        assert all(v["name"] != "kafka-tls" for v in vols)


@needs_render
def test_kafka_mtls_env_secret_and_mounts():
    r = render(TLS)
    (cm,) = cr.find(r, "ConfigMap", "pvh-app-config")
    d = cm["data"]
    assert d["KAFKA_SECURITY_PROTOCOL"] == "SSL"
    assert d["KAFKA_SSL_CAFILE"] == "/etc/pvh/kafka/ca.pem"
    assert d["KAFKA_SSL_CERTFILE"] == "/etc/pvh/kafka/service.cert"
    assert d["KAFKA_SSL_KEYFILE"] == "/etc/pvh/kafka/service.key"
    (sec,) = cr.find(r, "Secret", "pvh-app-kafka-tls")
    assert set(sec.get("stringData", sec.get("data", {}))) == {
        "ca.pem",
        "service.cert",
        "service.key",
    }
    for name in ("api-gateway", "celery-worker", "kafka-consumer"):
        (dep,) = cr.find(r, "Deployment", f"pvh-app-{name}")
        spec = dep["spec"]["template"]["spec"]
        assert spec["securityContext"]["fsGroup"] == BASE["runAsUser"]
        vol = next(v for v in spec["volumes"] if v["name"] == "kafka-tls")
        assert vol["secret"]["defaultMode"] == 0o440
        mounts = spec["containers"][0]["volumeMounts"]
        assert any(m["name"] == "kafka-tls" and m["readOnly"] for m in mounts)
    (beat,) = cr.find(r, "Deployment", "pvh-app-celery-beat")
    assert all(
        v["name"] != "kafka-tls" for v in beat["spec"]["template"]["spec"].get("volumes", [])
    )


@needs_render
def test_kafka_sasl_mode_has_no_client_cert():
    r = render(
        {
            "kafkaTls": {"enabled": True, "mode": "sasl"},
            "kafkaTlsSecrets": {"caPem": "CA"},
            "secrets": {"KAFKA_SASL_USERNAME": "u", "KAFKA_SASL_PASSWORD": "p"},
        }
    )
    (cm,) = cr.find(r, "ConfigMap", "pvh-app-config")
    assert cm["data"]["KAFKA_SECURITY_PROTOCOL"] == "SASL_SSL"
    assert "KAFKA_SSL_CERTFILE" not in cm["data"]
    (sec,) = cr.find(r, "Secret", "pvh-app-kafka-tls")
    assert set(sec.get("stringData", sec.get("data", {}))) == {"ca.pem"}


@needs_render
def test_preflight_requires_kafka_tls_material():
    msg = fail_text({"preflight": {"enabled": True}, "kafkaTls": {"enabled": True}})
    for k in ("kafkaTlsSecrets.caPem", "kafkaTlsSecrets.serviceCert", "kafkaTlsSecrets.serviceKey"):
        assert k in msg
    assert "secrets.KAFKA_USERNAME" not in msg


@needs_render
def test_preflight_requires_sasl_credentials_with_tls_disabled():
    msg = fail_text({"preflight": {"enabled": True}})
    assert "secrets.KAFKA_USERNAME" in msg
    assert "secrets.KAFKA_PASSWORD" in msg


# ---- FQDN egress
@needs_render
def test_fqdn_off_by_default_no_anp_and_broad_rules_remain():
    r = render()
    assert not cr.find(r, "ApplicationNetworkPolicy")
    assert [443] in egress_ports(r, "pvh-api-gateway-ingress")


@needs_render
def test_fqdn_mode_emits_per_workload_anps():
    r = render(FQDN)
    names = {d["metadata"]["name"] for d in cr.find(r, "ApplicationNetworkPolicy")}
    assert names == {
        "pvh-fqdn-egress-api-gateway",
        "pvh-fqdn-egress-celery-worker",
        "pvh-fqdn-egress-celery-beat",
        "pvh-fqdn-egress-kafka-consumer",
        "pvh-fqdn-egress-keycloak",
    }
    for d in cr.find(r, "ApplicationNetworkPolicy"):
        assert d["apiVersion"] == "networking.k8s.aws/v1alpha1"


@needs_render
def test_fqdn_mode_domains_and_ports():
    r = render(FQDN)
    (gw,) = cr.find(r, "ApplicationNetworkPolicy", "pvh-fqdn-egress-api-gateway")
    rules = {
        tuple(e["to"][0]["domainNames"]): sorted({p["port"] for p in e["ports"]})
        for e in gw["spec"]["egress"]
    }
    assert rules[("pg-pvh-proj.a.aivencloud.com",)] == [24321]
    assert rules[("kafka-pvh-proj.a.aivencloud.com",)] == [24324]
    flat = {d for k in rules for d in k}
    assert "abc123.c0.us-east1.gcp.weaviate.cloud" in flat
    assert "q1.us-east-1-0.aws.cloud.qdrant.io" in flat
    assert "api.openai.com" in flat
    (beat,) = cr.find(r, "ApplicationNetworkPolicy", "pvh-fqdn-egress-celery-beat")
    assert [tuple(e["to"][0]["domainNames"]) for e in beat["spec"]["egress"]] == [
        ("pg-pvh-proj.a.aivencloud.com",)
    ]


@needs_render
def test_fqdn_qdrant_uses_host_and_port_when_url_is_empty():
    r = render(
        {
            "secrets": {"QDRANT_URL": ""},
            "env": {"QDRANT_HOST": "qdrant.example.com", "QDRANT_PORT": 7443},
        }
        | FQDN
    )
    (gw,) = cr.find(r, "ApplicationNetworkPolicy", "pvh-fqdn-egress-api-gateway")
    assert any(
        rule["to"][0]["domainNames"] == ["qdrant.example.com"]
        and [port["port"] for port in rule["ports"]] == [7443, 6333, 6334]
        for rule in gw["spec"]["egress"]
    )


@needs_render
def test_fqdn_mode_drops_broad_ipblock_rules_on_app_policies():
    r = render(FQDN)
    for n in POLICY_NAMES:
        assert egress_ports(r, n) == [], n


@needs_render
@pytest.mark.parametrize(
    "bad",
    [
        {"env": {"KAFKA_BROKERS": ""}},
        {"secrets": {"DATABASE_URL": ""}},
        {"secrets": {"WEAVIATE_URL": ""}},
        {"keycloak": {"db": {"host": ""}}},
    ],
)
def test_fqdn_mode_fails_closed_on_missing_hostnames(bad):
    fail_text(cr.deep_merge(FQDN, bad))


# ---- pre-existing guards still fire (regression for earlier stages)
@needs_render
def test_real_phi_over_http_still_refused():
    assert "Real PHI" in fail_text({"env": {"ALLOW_REAL_PHI": "true"}})
