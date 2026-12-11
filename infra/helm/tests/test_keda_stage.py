"""Stage 12.6 tests: KEDA ScaledObject on the Redis doc-ingest queue.
Static only (no helm binary)."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

HELM = Path(__file__).resolve().parents[1]
CHART = HELM / "pvh-app"
T = CHART / "templates"
ROOT = HELM.parents[1]
BASE = yaml.safe_load((CHART / "values.yaml").read_text())
AS = BASE["celeryWorker"]["autoscaling"]


def code(path: Path) -> str:
    return "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("#")
    )


def test_scaled_queue_is_the_one_the_worker_consumes():
    """The ScaledObject must watch the exact queue the worker's --queues names,
    and the queue the Kafka consumer dispatches into."""
    worker = (T / "deployment-celery-worker.yaml").read_text()
    assert f"--queues={AS['queueName']}" in worker
    consumer = (ROOT / "ingestion/src/workers/stream_consumer.py").read_text()
    if consumer:
        assert f'queue="{AS["queueName"]}"' in consumer


def test_redis_address_matches_in_cluster_redis_service():
    redis = code(T / "redis.yaml")
    assert re.search(r"kind: Service\nmetadata:\n  name: redis\n", redis)
    assert AS["redisAddress"] == "redis.pvh.svc.cluster.local:6379"
    assert AS["redisDatabase"] == 0  # REDIS_URL default is .../0
    assert "redis://redis:6379/0" in (T / "secret.yaml").read_text()


def test_scaledobject_targets_worker_deployment_with_redis_trigger():
    s = code(T / "scaledobject-celery-worker.yaml")
    assert "apiVersion: keda.sh/v1alpha1" in s and "kind: ScaledObject" in s
    assert "type: redis" in s and "listName" in s and "listLength" in s
    assert "-celery-worker" in s and "scaleTargetRef" in s
    # no CPU/Prometheus metric: wrong signal / nothing to scrape it
    assert "prometheus" not in s.lower() and "cpu" not in s.lower()


def test_scaledobject_values_are_quoted_strings_for_keda_metadata():
    s = code(T / "scaledobject-celery-worker.yaml")
    for key in ["address", "databaseIndex", "listName", "listLength"]:
        assert re.search(rf"{key}: .*\| quote", s), key


def test_cpu_hpas_for_workers_are_gone():
    assert "HorizontalPodAutoscaler" not in code(T / "deployment-celery-worker.yaml")
    assert "HorizontalPodAutoscaler" not in code(T / "deployment-kafka-consumer.yaml")
    assert "autoscaling" not in BASE["kafkaConsumer"]  # fixed replicas by decision


def test_replicas_omitted_when_keda_owns_scaling():
    w = (T / "deployment-celery-worker.yaml").read_text()
    assert "if not .Values.celeryWorker.autoscaling.enabled" in w
    # kafka-consumer keeps a fixed replicas field
    assert re.search(
        r"^  replicas: \{\{ \.Values\.kafkaConsumer\.replicas \}\}",
        (T / "deployment-kafka-consumer.yaml").read_text(),
        re.M,
    )


def test_user_decisions_reflected_in_defaults():
    assert AS["minReplicas"] == 1  # decision: min 1
    assert AS["maxReplicas"] == 6
    assert (
        AS["targetQueueLength"] == 2 * BASE["celeryWorker"]["concurrency"]
    )  # placeholder = 2x slots
    assert AS["enabled"] is False  # base: no KEDA CRDs needed for helm template


def test_every_env_shape_enables_keda():
    for n in ["dev", "staging", "prod"]:
        v = yaml.safe_load((HELM / "values" / f"{n}.yaml").read_text())
        assert v["celeryWorker"]["autoscaling"]["enabled"] is True, n


def test_scale_down_is_slow_and_grace_period_covers_warm_shutdown():
    s = code(T / "scaledobject-celery-worker.yaml")
    assert "stabilizationWindowSeconds" in s and "type: Pods" in s and "value: 1" in s
    assert AS["scaleDownStabilizationSeconds"] >= 300
    w = code(T / "deployment-celery-worker.yaml")
    assert (
        "terminationGracePeriodSeconds: {{ .Values.celeryWorker.terminationGracePeriodSeconds }}"
        in w
    )
    assert (
        BASE["celeryWorker"]["terminationGracePeriodSeconds"] > 30
    )  # k8s default would SIGKILL mid-task


def test_min_not_below_one_cannot_silently_scale_to_zero():
    assert AS["minReplicas"] >= 1


def test_keda_can_reach_redis_through_default_deny():
    n = code(T / "networkpolicy-keda.yaml")
    assert "kubernetes.io/metadata.name: keda" in n
    assert "app.kubernetes.io/name: keda-operator" in n
    assert "app.kubernetes.io/name: redis" in n and "port: 6379" in n
    assert ".Values.celeryWorker.autoscaling.enabled" in n


def test_keda_release_values_and_makefile():
    kv = yaml.safe_load((HELM / "values/keda.yaml").read_text())
    assert set(kv) == {"resources"}  # only resource overrides: no guessed chart keys
    mk = (ROOT / "Makefile").read_text()
    assert "KEDA_CHART_VERSION ?= 2.21.0" in mk
    assert re.search(
        r"deploy-dev:\n\t\$\(MAKE\) terraform-apply\n\t\$\(MAKE\) vault-install\n\t\$\(MAKE\) keda-install",
        mk,
    )
    assert re.search(r"^terraform-destroy:\s*vault-teardown keda-teardown", mk, re.M)
    for t in ["keda-install", "keda-status", "keda-teardown"]:
        assert f"\n{t}:" in mk and t in mk.split("\nSHELL")[0]


def test_deploy_workflow_installs_keda_before_app():
    wf = (ROOT / ".github/workflows/deploy.yml").read_text()
    yaml.safe_load(wf)
    assert wf.index("Install KEDA") < wf.index("Helm deploy (atomic")
    assert "--version 2.21.0" in wf


def test_prometheus_lag_alert_unchanged_by_this_stage():
    rules = (ROOT / "infra/prometheus/alert_rules.yml").read_text()
    assert "pvh_kafka_consumer_lag > 5000" in rules  # still the alert, no longer a scaler
