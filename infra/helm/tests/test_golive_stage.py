"""Stage 12.9 tests: go-live checklist, runbooks, golive_check.py, smoke test,
and the Kafka-TLS rollout checksum (ADR-027). Static/offline; nothing here
talks to a cluster (the live checks run against canned kubectl output)."""

from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
import sys
from pathlib import Path

import chart_render as cr
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location("golive_check", ROOT / "scripts" / "golive_check.py")
gc = importlib.util.module_from_spec(SPEC)
sys.modules["golive_check"] = gc
SPEC.loader.exec_module(gc)

needs_render = pytest.mark.skipif(not cr.available(), reason="no go toolchain for render harness")


def clone(tmp_path: Path) -> Path:
    """A minimal copy of the files the script reads, safe to mutate."""
    for rel in (
        "docs/GO_LIVE_CHECKLIST.md",
        "Makefile",
        ".github/workflows/deploy.yml",
        ".github/workflows/terraform.yml",
        ".github/workflows/ci.yml",
        "infra/helm/pvh-app/values.yaml",
        "infra/helm/pvh-app/templates/vault-guard.yaml",
        "infra/helm/pvh-app/templates/ingressclass.yaml",
        "infra/helm/pvh-app/templates/keycloak-guard.yaml",
        "infra/helm/values/dev.yaml",
        "infra/helm/values/staging.yaml",
        "infra/helm/values/prod.yaml",
        "infra/terraform/bootstrap/ecr.tf",
    ):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dst)
    shutil.copytree(ROOT / "docs" / "runbooks", tmp_path / "docs" / "runbooks")
    return tmp_path


def results(root: Path) -> dict[str, gc.Result]:
    return {r.id: r for r in (check(root) for check in gc.OFFLINE)}


# ------------------------------------------------------------ the real repo
@pytest.mark.skipif(
    not (ROOT / ".git").exists(), reason="not a git checkout (e.g. an unpacked dump)"
)
def test_repo_has_no_key_material_in_the_current_tree():
    assert not (ROOT / "certs").exists()
    tracked = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert not [p for p in tracked if re.search(r"(^|/)(certs/.*|.*\.key|.*\.pem)$", p)]


def test_checklist_and_script_list_the_same_items():
    ids = set(gc.checklist_state(ROOT))
    assert ids == {f"RW-{n:02d}" for n in range(1, 12)} | {f"PHI-{n:02d}" for n in range(1, 11)}
    assert set(gc.PHI_AUTO) | set(gc.PHI_MANUAL) == {i for i in ids if i.startswith("PHI")}


def test_every_phi_gate_is_unmet_today():
    res = gc.phi_results("prod", ROOT)
    assert len(res) == 10 and all(r.status == gc.FAIL for r in res)
    assert all(not v for k, v in gc.checklist_state(ROOT).items() if k.startswith("PHI"))


def test_phi_target_exits_nonzero_and_says_not_ready():
    p = subprocess.run(
        [sys.executable, str(ROOT / "scripts/golive_check.py"), "--target", "phi"],
        capture_output=True,
        text=True,
    )
    assert p.returncode == 1 and "NOT READY for real PHI" in p.stdout


def test_default_target_passes_when_key_material_is_absent(tmp_path, capsys):
    root = clone(tmp_path)
    assert gc.main([], root=root) == 0
    output = capsys.readouterr().out
    assert "RW-08" in output and "no key material" in output


def test_make_targets_exist_and_call_the_script():
    mk = (ROOT / "Makefile").read_text()
    for t, arg in (
        ("golive-check", ""),
        ("golive-check-live", "--live"),
        ("golive-check-phi", "--target phi"),
    ):
        m = re.search(rf"^{t}:\n\t(.+)$", mk, re.M)
        assert m and "scripts/golive_check.py" in m.group(1) and arg in m.group(1)


# ------------------------------------------------------------ mutations (the checks have teeth)
def test_rw01_fails_when_real_phi_is_enabled(tmp_path):
    root = clone(tmp_path)
    p = root / "infra/helm/values/prod.yaml"
    p.write_text(p.read_text() + '\nenv:\n  ALLOW_REAL_PHI: "true"\n')
    assert results(root)["RW-01"].status == gc.FAIL


def test_rw01_handles_empty_values_documents(tmp_path):
    values = tmp_path / "infra/helm/pvh-app/values.yaml"
    values.parent.mkdir(parents=True)
    values.write_text("")
    dev_values = tmp_path / "infra/helm/values/dev.yaml"
    dev_values.parent.mkdir(parents=True)
    dev_values.write_text("env:\n")

    assert gc.rw_01(tmp_path).status == gc.PASS


def test_rw02_fails_when_vault_guard_removed(tmp_path):
    root = clone(tmp_path)
    (root / "infra/helm/pvh-app/templates/vault-guard.yaml").write_text("# nothing\n")
    assert results(root)["RW-02"].status == gc.FAIL


def test_rw04_fails_on_push_trigger(tmp_path):
    root = clone(tmp_path)
    p = root / ".github/workflows/deploy.yml"
    p.write_text(
        p.read_text().replace(
            "on:\n  workflow_dispatch:",
            "on:\n  push:\n    branches: [main]\n  workflow_dispatch:",
            1,
        )
    )
    assert results(root)["RW-04"].status == gc.FAIL


def test_rw05_fails_on_mutable_ecr(tmp_path):
    root = clone(tmp_path)
    p = root / "infra/terraform/bootstrap/ecr.tf"
    p.write_text(p.read_text().replace("IMMUTABLE", "MUTABLE"))
    assert results(root)["RW-05"].status == gc.FAIL


def test_rw06_catches_unknown_make_target_and_missing_runbook(tmp_path):
    root = clone(tmp_path)
    rb = root / "docs/runbooks/01-review-window.md"
    rb.write_text(rb.read_text() + "\nRun `make no-such-target` now.\n")
    r = results(root)["RW-06"]
    assert r.status == gc.FAIL and "no-such-target" in r.message
    (root / "docs/runbooks/README.md").unlink()
    assert "README.md missing" in results(root)["RW-06"].message


def test_rw06_catches_unknown_workflow_reference(tmp_path):
    root = clone(tmp_path)
    rb = root / "docs/runbooks/02-deploy-and-rollback.md"
    rb.write_text(rb.read_text() + "\nSee `.github/workflows/ghost.yml`.\n")
    assert "ghost.yml" in results(root)["RW-06"].message


def test_rw07_catches_checklist_drift(tmp_path):
    root = clone(tmp_path)
    p = root / "docs/GO_LIVE_CHECKLIST.md"
    p.write_text(p.read_text().replace("- [ ] **PHI-10**", "- [ ] **PHI-99**"))
    r = results(root)["RW-07"]
    assert r.status == gc.FAIL and "PHI-99" in r.message


def test_rw08_fails_when_git_tracks_key_material(tmp_path):
    root = clone(tmp_path)
    (root / "certs").mkdir()
    (root / "certs" / "service.key").write_text("not a real key\n")
    r = results(root)["RW-08"]
    assert r.status == gc.WARN  # on disk, not a git repo / not tracked
    git = shutil.which("git")
    if git:
        subprocess.run([git, "-C", str(root), "init", "-q"], check=True)
        subprocess.run([git, "-C", str(root), "add", "-f", "certs/service.key"], check=True)
        r = results(root)["RW-08"]
        assert r.status == gc.FAIL and "rotate" in r.message


def test_rw08_fails_when_key_material_only_remains_in_git_history(tmp_path):
    root = tmp_path
    (root / "certs").mkdir()
    key = root / "certs" / "service.key"
    key.write_text("not a real key\n")
    git = shutil.which("git")
    if not git:
        pytest.skip("git is not installed")
    subprocess.run([git, "-C", str(root), "init", "-q"], check=True)
    subprocess.run([git, "-C", str(root), "add", "certs/service.key"], check=True)
    subprocess.run(
        [
            git,
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "add key",
        ],
        check=True,
    )
    key.unlink()
    subprocess.run([git, "-C", str(root), "add", "-u"], check=True)
    subprocess.run(
        [
            git,
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "remove key",
        ],
        check=True,
    )
    r = gc.rw_08(root)
    assert r.status == gc.FAIL and "git history" in r.message


def test_rw09_fails_without_smoke_step(tmp_path):
    root = clone(tmp_path)
    p = root / ".github/workflows/deploy.yml"
    wf = yaml.safe_load(p.read_text())
    wf["jobs"]["deploy"]["steps"] = [
        s for s in wf["jobs"]["deploy"]["steps"] if not s.get("name", "").startswith("Smoke")
    ]
    p.write_text(yaml.safe_dump(wf, sort_keys=False))
    assert results(root)["RW-09"].status == gc.FAIL


def test_manual_items_pass_only_when_ticked(tmp_path):
    root = clone(tmp_path)
    p = root / "docs/GO_LIVE_CHECKLIST.md"
    p.write_text(p.read_text().replace("- [ ] **RW-10**", "- [x] **RW-10**"))
    assert results(root)["RW-10"].status == gc.PASS
    assert results(root)["RW-11"].status == gc.MANUAL


def test_phi_gates_turn_green_only_with_values_and_ticks(tmp_path):
    root = clone(tmp_path)
    prod = root / "infra/helm/values/prod.yaml"
    prod.write_text(
        prod.read_text()
        + "\nvault:\n  ephemeral: false\nkeycloak:\n  importRealm: false\nkafkaTls:\n  enabled: true\n"
        + "networkPolicies:\n  fqdnEgress:\n    enabled: true\ningress:\n  host: pvh.example.org\n  certificateArns: [arn:aws:acm:x]\n"
    )
    res = {r.id: r.status for r in gc.phi_results("prod", root)}
    assert all(res[i] == gc.PASS for i in gc.PHI_AUTO)
    assert all(res[i] == gc.FAIL for i in gc.PHI_MANUAL)
    cl = root / "docs/GO_LIVE_CHECKLIST.md"
    cl.write_text(re.sub(r"- \[ \] \*\*(PHI-\d+)\*\*", r"- [x] **\1**", cl.read_text()))
    assert gc.main(["--target", "phi", "--values-env", "prod"], root=root) == 0


# ------------------------------------------------------------ live checks (canned kubectl output)
def _live(deps, ing, so):
    def run(args):
        if "deploy" in args:
            return {"items": deps}
        if "ingress" in args:
            return {"items": ing}
        return {"items": so}

    return {r.id: r for r in gc.live_results("pvh", run)}


GOOD_DEP = [
    {"metadata": {"name": "a"}, "spec": {"replicas": 2}, "status": {"availableReplicas": 2}}
]
GOOD_ING = [{"status": {"loadBalancer": {"ingress": [{"hostname": "x.elb.amazonaws.com"}]}}}]
GOOD_SO = [
    {"metadata": {"name": "s"}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}
]


def test_live_checks_pass_on_a_healthy_cluster():
    assert all(r.status == gc.PASS for r in _live(GOOD_DEP, GOOD_ING, GOOD_SO).values())


def test_live_checks_flag_each_failure():
    bad_dep = [
        {"metadata": {"name": "w"}, "spec": {"replicas": 3}, "status": {"availableReplicas": 1}}
    ]
    assert _live(bad_dep, GOOD_ING, GOOD_SO)["LIVE-01"].status == gc.FAIL
    assert _live(GOOD_DEP, [{"status": {}}], GOOD_SO)["LIVE-02"].status == gc.FAIL
    bad_so = [
        {
            "metadata": {"name": "s"},
            "status": {"conditions": [{"type": "Ready", "status": "False"}]},
        }
    ]
    assert _live(GOOD_DEP, GOOD_ING, bad_so)["LIVE-03"].status == gc.FAIL
    assert _live([], GOOD_ING, GOOD_SO)["LIVE-01"].status == gc.FAIL


def test_live_checks_report_unreachable_cluster():
    def boom(args):
        raise RuntimeError("no cluster")

    (r,) = gc.live_results("pvh", boom)
    assert r.id == "LIVE-00" and r.status == gc.FAIL


# ------------------------------------------------------------ docs content
RUNBOOKS = sorted((ROOT / "docs/runbooks").glob("*.md"))


def test_six_runbooks_plus_index():
    names = [p.name for p in RUNBOOKS]
    assert names == [
        "01-review-window.md",
        "02-deploy-and-rollback.md",
        "03-secrets-and-certs.md",
        "04-vector-store-dr.md",
        "05-incident-triage.md",
        "06-teardown-and-recovery.md",
        "README.md",
    ]
    index = (ROOT / "docs/runbooks/README.md").read_text()
    for n in names[:-1]:
        assert f"docs/runbooks/{n}" in index


def test_runbooks_state_the_honest_caveats():
    triage = (ROOT / "docs/runbooks/05-incident-triage.md").read_text()
    assert "no Prometheus, Alertmanager or Grafana" in triage.replace("**", "")
    assert "no reconciliation job" in (
        ROOT / "docs/runbooks/04-vector-store-dr.md"
    ).read_text().replace("**", "")
    assert "None of it has been run" in (ROOT / "docs/runbooks/README.md").read_text().replace(
        "**", ""
    )


def test_runbook_commands_match_the_repo():
    mk = (ROOT / "Makefile").read_text()
    for t in (
        "vault-status",
        "ingress-hostname",
        "keycloak-port-forward",
        "vault-teardown",
        "keda-teardown",
        "terraform-destroy",
        "terraform-apply",
    ):
        assert re.search(rf"^{t}:", mk, re.M), t
    text = "\n".join(p.read_text() for p in RUNBOOKS)
    assert "VECTOR_BACKEND=qdrant" in text and "dr_switch_to_qdrant" not in text
    assert "768h" in text  # vault.tokenPeriod as in values.yaml
    values = yaml.safe_load((ROOT / "infra/helm/pvh-app/values.yaml").read_text())
    assert values["vault"]["tokenPeriod"] == "768h"


def test_alert_names_in_triage_exist_in_the_alert_rules():
    rules = (ROOT / "infra/prometheus/alert_rules.yml").read_text()
    triage = (ROOT / "docs/runbooks/05-incident-triage.md").read_text()
    for name in set(re.findall(r"`(PVH[A-Za-z]+?)\*?`", triage)):
        assert f"alert: {name.rstrip('*')}" in rules or name in ("PVHKafkaConsumerLag",), name


def test_chart_really_deploys_no_monitoring_stack():
    """The triage runbook and PHI-06 claim this; keep them honest."""
    tpl = ROOT / "infra/helm/pvh-app/templates"
    kinds = ""
    for f in tpl.glob("*.yaml"):
        kinds += f.read_text()
    assert not re.search(r"image:.*(prometheus|grafana|alertmanager)", kinds, re.I)
    assert "ServiceMonitor" not in kinds


# ------------------------------------------------------------ smoke test in deploy.yml
DEPLOY = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())


def _smoke() -> dict:
    return next(
        s for s in DEPLOY["jobs"]["deploy"]["steps"] if s.get("name", "").startswith("Smoke test")
    )


def test_smoke_runs_after_helm_and_before_secrets_cleanup():
    names = [s.get("name", "") for s in DEPLOY["jobs"]["deploy"]["steps"]]
    i = next(k for k, n in enumerate(names) if n.startswith("Smoke test"))
    assert (
        next(k for k, n in enumerate(names) if n.startswith("Helm deploy"))
        < i
        < names.index("Remove secrets values file")
    )


def test_smoke_is_health_only_and_strict_about_postgres():
    run = _smoke()["run"]
    assert "/health" in run and "/ready" in run
    assert 'checks.get("postgres") != "ok"' in run  # "not_initialized" must not pass
    assert "port-forward svc/pvh-app-api-gateway" in run and "8000" in run
    assert "ALB hostname" in run
    for write in ("POST", "-X PUT", "--data", "-d "):
        assert write not in run, write


def test_smoke_script_is_valid_bash_and_python():
    run = _smoke()["run"]
    p = subprocess.run(["bash", "-n"], input=run, text=True, capture_output=True)
    assert p.returncode == 0, p.stderr
    py = re.search(r"<< 'PY'\n(.*?)\nPY", run, re.S).group(1)
    compile(py, "smoke", "exec")


# ------------------------------------------------------------ kafka-tls rollout checksum
@needs_render
def test_kafka_tls_secret_change_rolls_the_pods():
    tls = {
        "kafkaTls": {"enabled": True},
        "kafkaTlsSecrets": {"caPem": "CA", "serviceCert": "CERT", "serviceKey": "KEY"},
    }
    a = cr.render(cr.sample_values("dev", tls))
    tls2 = {**tls, "kafkaTlsSecrets": {"caPem": "CA", "serviceCert": "CERT2", "serviceKey": "KEY"}}
    b = cr.render(cr.sample_values("dev", tls2))
    for name in ("api-gateway", "celery-worker", "kafka-consumer"):
        (da,) = cr.find(a, "Deployment", f"pvh-app-{name}")
        (db,) = cr.find(b, "Deployment", f"pvh-app-{name}")
        ca = da["spec"]["template"]["metadata"]["annotations"]["checksum/kafka-tls"]
        cb = db["spec"]["template"]["metadata"]["annotations"]["checksum/kafka-tls"]
        assert ca and ca != cb, name
    (beat,) = cr.find(a, "Deployment", "pvh-app-celery-beat")
    assert "checksum/kafka-tls" not in beat["spec"]["template"]["metadata"].get("annotations", {})


@needs_render
def test_no_kafka_tls_checksum_when_tls_is_off():
    r = cr.render(cr.sample_values("dev"))
    for d in cr.find(r, "Deployment"):
        assert "checksum/kafka-tls" not in d["spec"]["template"]["metadata"].get("annotations", {})
