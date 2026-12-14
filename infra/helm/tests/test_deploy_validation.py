"""Validation of the changes made while deploying for real (post Stage 12.9).

Covers: exec probes that replaced `pgrep`, the Vault IRSA switch (Pod
Identity -> IRSA), and the CI-green gate. Probe behaviour is tested by RUNNING
the rendered probe commands in a clean PID namespace (see `ns_run`)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import chart_render as cr
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TF = ROOT / "infra" / "terraform"
needs_render = pytest.mark.skipif(not cr.available(), reason="no go toolchain for render harness")

PROBES = {
    "pvh-app-celery-beat": ["celery", "-A", "x", "beat"],
    "pvh-app-kafka-consumer": ["python", "-m", "x.stream_consumer"],
}


def _probe(name: str) -> list[str]:
    r = cr.render(cr.sample_values("dev"))
    (d,) = cr.find(r, "Deployment", name)
    return d["spec"]["template"]["spec"]["containers"][0]["livenessProbe"]["exec"]["command"]


def _can_unshare() -> bool:
    if not shutil.which("unshare"):
        return False
    return (
        subprocess.run(
            ["unshare", "--pid", "--fork", "--mount-proc", "true"], capture_output=True
        ).returncode
        == 0
    )


# ------------------------------------------------------------ probes
@needs_render
@pytest.mark.parametrize("name", PROBES)
def test_probe_script_excludes_its_own_process(name):
    """Regression: the first exec probes matched their own command line (it contains the
    search strings), so they returned 0 forever and could never restart a dead pod."""
    cmd = _probe(name)
    assert cmd[:2] == ["python3", "-c"]
    script = cmd[2]
    assert "os.getpid()" in script and "p.parent.name != me" in script
    compile(script, name, "exec")


@needs_render
@pytest.mark.skipif(
    not _can_unshare(), reason="needs unshare --pid --mount-proc (root) for a clean /proc"
)
def test_probes_fail_without_the_process_and_pass_with_it(tmp_path):
    (tmp_path / "probes.json").write_text(json.dumps({n: _probe(n) for n in PROBES}))
    runner = tmp_path / "run.py"
    runner.write_text(
        textwrap.dedent(
            f"""
            import json, subprocess, time
            probes = json.load(open({str(tmp_path / "probes.json")!r}))
            pats = {PROBES!r}
            out = {{}}
            for dep, probe in probes.items():
                none = subprocess.run(probe).returncode
                fake = subprocess.Popen(["python3", "-c", "import time; time.sleep(30)"] + pats[dep])
                time.sleep(0.5)
                some = subprocess.run(probe).returncode
                fake.kill(); fake.wait()
                out[dep] = (none, some)
            print(json.dumps(out))
            """
        )
    )
    p = subprocess.run(
        ["unshare", "--pid", "--fork", "--mount-proc", sys.executable, str(runner)],
        capture_output=True,
        text=True,
    )
    assert p.returncode == 0, p.stderr
    res = json.loads(p.stdout.strip().splitlines()[-1])
    for dep, (none, some) in res.items():
        assert none == 1, f"{dep}: probe passes with nothing running"
        assert some == 0, f"{dep}: probe fails with the process running"


@needs_render
def test_redis_and_beat_runtime_fixes_render():
    r = cr.render(cr.sample_values("dev"))
    (redis,) = cr.find(r, "StatefulSet", "pvh-app-redis") or cr.find(
        r, "Deployment", "pvh-app-redis"
    )
    spec = redis["spec"]["template"]["spec"]
    assert spec["securityContext"]["runAsUser"] == 999 and spec["securityContext"]["fsGroup"] == 999
    assert (
        any("emptyDir" in v for v in spec.get("volumes", []))
        or "volumeClaimTemplates" in redis["spec"]
    )
    (beat,) = cr.find(r, "Deployment", "pvh-app-celery-beat")
    args = beat["spec"]["template"]["spec"]["containers"][0]["args"]
    assert "-s" in args and args[args.index("-s") + 1] == "/tmp/celerybeat-schedule"


# ------------------------------------------------------------ Vault IRSA
def test_vault_role_uses_web_identity_trust_for_the_vault_serviceaccount():
    pod = (TF / "cluster/pod_identity.tf").read_text()
    assert "sts:AssumeRoleWithWebIdentity" in pod and "module.eks.oidc_provider_arn" in pod
    assert "system:serviceaccount:pvh:vault" in pod
    assert "pods.eks.amazonaws.com" not in pod and "aws_eks_pod_identity_association" not in pod
    assert "enable_irsa        = true" in (TF / "cluster/eks.tf").read_text()


def test_irsa_serviceaccount_matches_vault_chart_values():
    vals = yaml.safe_load((ROOT / "infra/helm/values/vault.yaml").read_text())
    sa = vals["server"]["serviceAccount"]
    assert sa["name"] == "vault"  # the name the role trust hard-codes
    assert sa.get("create", True) is not False


def test_deploy_and_makefile_annotate_the_role_that_terraform_creates():
    tf_name = re.search(
        r'name\s*=\s*"(pvh-\$\{var\.environment\}-vault-unseal)"',
        (TF / "cluster/pod_identity.tf").read_text(),
    )
    assert tf_name, "vault role name pattern changed"
    deploy = (ROOT / ".github/workflows/deploy.yml").read_text()
    assert "role/${CLUSTER_NAME}-vault-unseal" in deploy  # cluster = pvh-<environment> = pvh-dev
    assert "server.serviceAccount.annotations.eks\\.amazonaws\\.com/role-arn" in deploy
    mk = (ROOT / "Makefile").read_text()
    assert "terraform output -raw vault_unseal_role_arn" in mk
    assert 'output "vault_unseal_role_arn"' in (TF / "cluster/outputs.tf").read_text()


def test_deploy_checks_the_eks_oidc_issuer_and_waits_for_vault_before_the_app():
    wf = yaml.safe_load((ROOT / ".github/workflows/deploy.yml").read_text())
    names = [s.get("name", "") for s in wf["jobs"]["deploy"]["steps"]]
    i_oidc = next(i for i, n in enumerate(names) if "OIDC provider" in n)
    i_vault = next(i for i, n in enumerate(names) if "Install Vault" in n)
    i_app = next(i for i, n in enumerate(names) if n.startswith("Helm deploy"))
    assert i_oidc < i_vault < i_app
    vault = wf["jobs"]["deploy"]["steps"][i_vault]["run"]
    assert '.type == "awskms"' in vault and "initialized == false or .sealed == false" in vault


def test_deploy_role_may_read_what_the_irsa_checks_need():
    oidc = (TF / "bootstrap/github_oidc.tf").read_text()
    assert "eks:DescribeCluster" in oidc and "kms:DescribeKey" in oidc


def test_terraform_cluster_admin_includes_the_apply_role_for_teardown():
    tfvars = (TF / "cluster/envs/dev.tfvars").read_text()
    assert "role/pvh-github-actions-tf-apply" in tfvars


def test_explicit_availability_zones_are_in_the_region():
    tfvars = (TF / "cluster/envs/dev.tfvars").read_text()
    region = re.search(r'^aws_region\s*=\s*"([^"]+)"', tfvars, re.M).group(1)
    azs = re.search(r"^availability_zones\s*=\s*\[(.*?)\]", tfvars, re.M | re.S).group(1)
    names = re.findall(r'"([^"]+)"', azs)
    assert len(names) >= 2 and all(n.startswith(region) for n in names)
    assert "data.aws_availability_zones" not in (TF / "cluster/vpc.tf").read_text()


def test_no_temporary_kafka_debug_logging_left_in_api_gateway():
    """The aiokafka DEBUG toggle was a deployment-debugging aid; it must not ship."""
    main = (ROOT / "api-gateway/src/main.py").read_text()
    assert "setLevel(logging.DEBUG)" not in main and "aiokafka_log" not in main
    assert "Kafka producer start failed" in main  # the secret-free failure log stays


def test_pod_identity_agent_egress_is_gone_from_vault_policies():
    for p in (
        "infra/k8s/network-policies/12-vault.yaml",
        "infra/helm/pvh-app/templates/networkpolicy-vault.yaml",
    ):
        assert "169.254.170.23" not in (ROOT / p).read_text(), p
