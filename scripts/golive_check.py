#!/usr/bin/env python3
"""Machine-checkable half of docs/GO_LIVE_CHECKLIST.md (Stage 12.9, ADR-027).

    python scripts/golive_check.py                      # review-window readiness (offline)
    python scripts/golive_check.py --live               # + kubectl checks on the running cluster
    python scripts/golive_check.py --target phi --values-env prod
                                                        # real-PHI gates (expected to FAIL today)

Offline checks read the repository only; they prove the guards and gates are
WRITTEN, not that they work on a cluster. Items that cannot be checked by a
script are MANUAL: they pass only when ticked ``[x]`` in the checklist.

Exit codes: 0 = nothing failed, 1 = at least one FAIL (or, for --target phi,
any gate not satisfied), 2 = usage/internal error.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("PyYAML is required: pip install pyyaml")

ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs" / "GO_LIVE_CHECKLIST.md"
RUNBOOKS = ROOT / "docs" / "runbooks"
CHART = ROOT / "infra" / "helm" / "pvh-app"

PASS, FAIL, WARN, MANUAL = "PASS", "FAIL", "WARN", "MANUAL"


@dataclass
class Result:
    id: str
    status: str
    message: str


# ----------------------------------------------------------------- helpers
def read(rel: str | Path, root: Path = ROOT) -> str:
    p = Path(rel) if Path(rel).is_absolute() else root / rel
    return p.read_text(encoding="utf-8") if p.exists() else ""


def deep_merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        out[k] = (
            deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
        )
    return out


def load_values(env: str, root: Path = ROOT) -> dict:
    base = yaml.safe_load(read("infra/helm/pvh-app/values.yaml", root)) or {}
    over = yaml.safe_load(read(f"infra/helm/values/{env}.yaml", root)) or {}
    return deep_merge(base, over)


def checklist_state(root: Path = ROOT) -> dict[str, bool]:
    """{item id: ticked} parsed from the checklist's `- [ ] **ID** ...` lines."""
    text = read("docs/GO_LIVE_CHECKLIST.md", root)
    return {
        m.group(2): m.group(1) == "x"
        for m in re.finditer(r"^- \[( |x)\] \*\*((?:RW|PHI)-\d+)\*\*", text, re.M)
    }


def make_targets(root: Path = ROOT) -> set[str]:
    return set(re.findall(r"^([A-Za-z0-9_.-]+):", read("Makefile", root), re.M))


# ------------------------------------------------------- review-window checks
def rw_01(root: Path) -> Result:
    bad: list[str] = []
    for env in ("values", "dev", "staging", "prod"):
        vals = (
            load_values(env, root)
            if env != "values"
            else yaml.safe_load(read("infra/helm/pvh-app/values.yaml", root))
        ) or {}
        configured_env = vals.get("env") or {}
        if str(configured_env.get("ALLOW_REAL_PHI", "false")).lower() == "true":
            bad.append(env)
    return Result(
        "RW-01",
        FAIL if bad else PASS,
        f"ALLOW_REAL_PHI is true in: {', '.join(bad)}"
        if bad
        else "ALLOW_REAL_PHI is off in the chart defaults and every value shape",
    )


def rw_02(root: Path) -> Result:
    guard = read("infra/helm/pvh-app/templates/vault-guard.yaml", root)
    eph = (
        (yaml.safe_load(read("infra/helm/pvh-app/values.yaml", root)) or {})
        .get("vault", {})
        .get("ephemeral")
    )
    ok = "fail" in guard and "ALLOW_REAL_PHI" in guard and eph is True
    return Result(
        "RW-02",
        PASS if ok else FAIL,
        "vault-guard blocks real PHI on ephemeral Vault"
        if ok
        else "vault guard missing or vault.ephemeral default changed",
    )


def rw_03(root: Path) -> Result:
    ing = read("infra/helm/pvh-app/templates/ingressclass.yaml", root)
    kc = read("infra/helm/pvh-app/templates/keycloak-guard.yaml", root)
    ok = "fail" in ing and "certificateArns" in ing and "fail" in kc and "importRealm" in kc
    return Result(
        "RW-03",
        PASS if ok else FAIL,
        "ingress (no TLS) and Keycloak seeded-realm guards present"
        if ok
        else "ingress or keycloak PHI guard missing",
    )


def rw_04(root: Path) -> Result:
    wf = yaml.safe_load(read(".github/workflows/deploy.yml", root)) or {}
    trig = wf.get("on") or wf.get(True) or {}
    ok = (
        set(trig) == {"workflow_dispatch"}
        and "verify" in wf.get("jobs", {})
        and wf["jobs"].get("deploy", {}).get("needs") == "verify"
    )
    return Result(
        "RW-04",
        PASS if ok else FAIL,
        "deploy is manual and gated on the verify job"
        if ok
        else "deploy.yml is not manual-only/verify-gated",
    )


def rw_05(root: Path) -> Result:
    ok = bool(re.search(r"IMMUTABLE", read("infra/terraform/bootstrap/ecr.tf", root)))
    return Result(
        "RW-05",
        PASS if ok else FAIL,
        "ECR tags are IMMUTABLE (images promoted by SHA)"
        if ok
        else "ECR repositories are not IMMUTABLE",
    )


def rw_06(root: Path) -> Result:
    problems: list[str] = []
    targets = make_targets(root)
    docs = [
        root / "docs" / "GO_LIVE_CHECKLIST.md",
        *sorted((root / "docs" / "runbooks").glob("*.md")),
    ]
    if not (root / "docs" / "runbooks" / "README.md").exists():
        problems.append("docs/runbooks/README.md missing")
    for d in docs:
        if not d.exists():
            problems.append(f"{d.relative_to(root)} missing")
            continue
        text = d.read_text(encoding="utf-8")
        for t in re.findall(r"`make ([A-Za-z0-9_.-]+)", text):
            if t not in targets:
                problems.append(f"{d.name}: unknown make target {t}")
        for w in re.findall(r"`\.github/workflows/([A-Za-z0-9_.-]+)`", text):
            if not (root / ".github" / "workflows" / w).exists():
                problems.append(f"{d.name}: unknown workflow {w}")
        for r in re.findall(r"`(docs/runbooks/[A-Za-z0-9_.-]+\.md)`", text):
            if not (root / r).exists():
                problems.append(f"{d.name}: unknown runbook {r}")
    return Result(
        "RW-06",
        FAIL if problems else PASS,
        "; ".join(problems)
        if problems
        else "runbooks exist; every make target / workflow / runbook they cite exists",
    )


def rw_07(root: Path) -> Result:
    in_doc = set(checklist_state(root))
    in_code = {f"RW-{n:02d}" for n in range(1, 12)} | {f"PHI-{n:02d}" for n in range(1, 11)}
    missing, extra = sorted(in_code - in_doc), sorted(in_doc - in_code)
    ok = not missing and not extra
    return Result(
        "RW-07",
        PASS if ok else FAIL,
        "checklist ids match the script"
        if ok
        else f"not in checklist: {missing}; not in script: {extra}",
    )


def rw_08(root: Path) -> Result:
    key_like = (
        [p for pat in ("*.key", "*.pem") for p in (root / "certs").glob(pat)]
        if (root / "certs").is_dir()
        else []
    )
    tracked: list[str] = []
    historical: list[str] = []
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files"], capture_output=True, text=True, timeout=30
        )
        if out.returncode == 0:
            tracked = [
                f
                for f in out.stdout.splitlines()
                if re.search(r"(^|/)(certs/.*|.*\.key|.*\.pem)$", f)
            ]
        history = subprocess.run(
            ["git", "-C", str(root), "log", "--all", "--format=", "--name-only", "--", "certs/"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if history.returncode == 0:
            historical = sorted({f.strip() for f in history.stdout.splitlines() if f.strip()})
    except (OSError, subprocess.SubprocessError):
        pass
    if tracked:
        return Result(
            "RW-08",
            FAIL,
            f"key material is tracked by git: {', '.join(tracked[:5])} -> rotate it in Aiven and remove it from history",
        )
    if historical:
        return Result(
            "RW-08",
            FAIL,
            f"key material remains in git history: {', '.join(historical[:5])} -> rotate it in Aiven and remove it from history",
        )
    if key_like:
        return Result(
            "RW-08",
            WARN,
            f"{len(key_like)} key/cert file(s) in certs/ on disk (untracked): keep out of git and the chart, pass via GitHub secrets",
        )
    return Result("RW-08", PASS, "no key material tracked or lying in certs/")


def rw_09(root: Path) -> Result:
    wf = yaml.safe_load(read(".github/workflows/deploy.yml", root)) or {}
    names = [s.get("name", "") for s in wf.get("jobs", {}).get("deploy", {}).get("steps", [])]
    i_smoke = next((i for i, n in enumerate(names) if n.startswith("Smoke test")), None)
    i_helm = next((i for i, n in enumerate(names) if n.startswith("Helm deploy")), None)
    ok = i_smoke is not None and i_helm is not None and i_smoke > i_helm
    return Result(
        "RW-09",
        PASS if ok else FAIL,
        "post-deploy smoke test runs after the Helm upgrade"
        if ok
        else "deploy.yml has no smoke test after the Helm upgrade",
    )


def rw_manual(item: str, text: str) -> Callable[[Path], Result]:
    def check(root: Path) -> Result:
        ticked = checklist_state(root).get(item, False)
        return Result(
            item,
            PASS if ticked else MANUAL,
            f"{text} (ticked in checklist)"
            if ticked
            else f"{text} (tick in docs/GO_LIVE_CHECKLIST.md when done)",
        )

    return check


OFFLINE: list[Callable[[Path], Result]] = [
    rw_01,
    rw_02,
    rw_03,
    rw_04,
    rw_05,
    rw_06,
    rw_07,
    rw_08,
    rw_09,
    rw_manual(
        "RW-10", "ci.yml, deploy.yml and terraform.yml have each succeeded once on a real runner"
    ),
    rw_manual(
        "RW-11",
        "first live window: the 'unverified' items in runbook 01 were checked on a real cluster",
    ),
]


# --------------------------------------------------------------- PHI gates
def _get(d: dict, path: str):
    for part in path.split("."):
        d = d.get(part, {}) if isinstance(d, dict) else {}
    return d


PHI_AUTO: dict[str, tuple[str, Callable[[dict], bool]]] = {
    "PHI-01": (
        "Vault is durable (vault.ephemeral=false)",
        lambda v: _get(v, "vault.ephemeral") is False,
    ),
    "PHI-02": (
        "ALB serves TLS on a real domain (ingress.certificateArns and ingress.host set)",
        lambda v: bool(_get(v, "ingress.certificateArns")) and bool(_get(v, "ingress.host")),
    ),
    "PHI-03": (
        "real Keycloak realm (keycloak.importRealm=false)",
        lambda v: _get(v, "keycloak.importRealm") is False,
    ),
    "PHI-04": (
        "FQDN egress allow-list enabled",
        lambda v: _get(v, "networkPolicies.fqdnEgress.enabled") is True,
    ),
    "PHI-05": ("Kafka client TLS enabled", lambda v: _get(v, "kafkaTls.enabled") is True),
}
PHI_MANUAL = {
    "PHI-06": "metrics, alerting and dashboards run IN the cluster (none do today)",
    "PHI-07": "secrets no longer come from a plain Helm Secret fed by GitHub secrets (Vault/External Secrets)",
    "PHI-08": "BAAs signed with AWS, Aiven, Weaviate Cloud, Qdrant Cloud and every LLM provider; PHI_BAA_ACKNOWLEDGED set deliberately",
    "PHI-09": "Aiven Postgres backup + restore tested, and Postgres CA verified (sslmode verify-full, not require)",
    "PHI-10": "durable Vault backup/restore and unseal-key custody tested",
}


def phi_results(env: str, root: Path) -> list[Result]:
    vals = load_values(env, root)
    state = checklist_state(root)
    out = []
    for item, (text, fn) in PHI_AUTO.items():
        out.append(Result(item, PASS if fn(vals) else FAIL, text))
    for item, text in PHI_MANUAL.items():
        out.append(
            Result(
                item, PASS if state.get(item) else FAIL, f"{text} (manual: tick in the checklist)"
            )
        )
    return out


# ----------------------------------------------------------------- live checks
def _kubectl_json(args: list[str]) -> dict:
    out = subprocess.run(
        ["kubectl", *args, "-o", "json"], capture_output=True, text=True, timeout=60
    )
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip() or "kubectl failed")
    return json.loads(out.stdout)


def live_results(ns: str = "pvh", run: Callable[[list[str]], dict] = _kubectl_json) -> list[Result]:
    res: list[Result] = []
    try:
        deps = run(["-n", ns, "get", "deploy"])["items"]
    except Exception as e:  # noqa: BLE001
        return [Result("LIVE-00", FAIL, f"cannot read the cluster: {e}")]
    bad = [
        d["metadata"]["name"]
        for d in deps
        if d.get("status", {}).get("availableReplicas", 0)
        < max(d.get("spec", {}).get("replicas", 1), 1)
    ]
    res.append(
        Result(
            "LIVE-01",
            FAIL if bad or not deps else PASS,
            f"deployments not fully available: {', '.join(bad)}"
            if bad
            else (f"{len(deps)} deployments available" if deps else "no deployments found"),
        )
    )
    try:
        ing = run(["-n", ns, "get", "ingress"])["items"]
        hosts = [
            i["status"].get("loadBalancer", {}).get("ingress", [{}])[0].get("hostname") for i in ing
        ]
        res.append(
            Result(
                "LIVE-02",
                PASS if any(hosts) else FAIL,
                "ALB hostname assigned" if any(hosts) else "ingress has no ALB hostname yet",
            )
        )
    except Exception as e:  # noqa: BLE001
        res.append(Result("LIVE-02", FAIL, f"ingress: {e}"))
    try:
        so = run(["-n", ns, "get", "scaledobject"])["items"]
        notready = [
            s["metadata"]["name"]
            for s in so
            if not any(
                c.get("type") == "Ready" and c.get("status") == "True"
                for c in s.get("status", {}).get("conditions", [])
            )
        ]
        res.append(
            Result(
                "LIVE-03",
                FAIL if notready or not so else PASS,
                f"ScaledObject not Ready: {', '.join(notready)}"
                if notready
                else "KEDA ScaledObject Ready",
            )
        )
    except Exception as e:  # noqa: BLE001
        res.append(Result("LIVE-03", FAIL, f"scaledobject: {e}"))
    return res


# ------------------------------------------------------------------------ CLI
def _print(results: list[Result]) -> None:
    for r in results:
        print(f"[{r.status:<6}] {r.id}  {r.message}")


def main(argv: list[str] | None = None, root: Path = ROOT) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--target", choices=["rw", "phi"], default="rw")
    ap.add_argument(
        "--values-env",
        default="prod",
        choices=["dev", "staging", "prod"],
        help="value shape judged by --target phi",
    )
    ap.add_argument(
        "--live",
        action="store_true",
        help="also check the running cluster with kubectl (namespace pvh)",
    )
    args = ap.parse_args(argv)

    if args.target == "phi":
        results = phi_results(args.values_env, root)
        _print(results)
        unmet = [r.id for r in results if r.status != PASS]
        print(
            f"\nReal-PHI gates: {len(results) - len(unmet)}/{len(results)} satisfied."
            + (
                f" NOT READY for real PHI; unmet: {', '.join(unmet)}"
                if unmet
                else " All satisfied."
            )
        )
        return 1 if unmet else 0

    results = [check(root) for check in OFFLINE]
    if args.live:
        results += live_results()
    _print(results)
    failed = [r.id for r in results if r.status == FAIL]
    manual = [r.id for r in results if r.status == MANUAL]
    print(
        f"\n{len(results) - len(failed) - len(manual)} passed, {len(failed)} failed, {len(manual)} manual item(s) open."
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
