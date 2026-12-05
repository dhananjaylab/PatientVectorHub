"""Render the pvh-app chart in tests with the stdlib-only Go harness in
./render_harness (see its header: an approximation of Helm, NOT Helm).

The harness is used even when a real `helm` binary is installed, so the same
tests behave the same on every machine. Real Helm is exercised separately by
ci.yml's `helm-chart` job (`helm lint` + `helm template`). Tests skip via
`available()` when there is no Go toolchain.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
CHART = HERE.parent / "pvh-app"
VALUES_DIR = HERE.parent / "values"
HARNESS = HERE / "render_harness"
_BIN = Path(tempfile.gettempdir()) / "pvh-chart-render-bin"


class RenderError(Exception):
    pass


def available() -> bool:
    return bool(shutil.which("go"))


def _build() -> Path:
    src = max(p.stat().st_mtime for p in HARNESS.glob("*.go"))
    if not _BIN.exists() or _BIN.stat().st_mtime < src:
        r = subprocess.run(
            ["go", "build", "-o", str(_BIN), "."], cwd=HARNESS, capture_output=True, text=True
        )
        if r.returncode:
            raise RenderError("go build failed: " + r.stderr)
    return _BIN


def deep_merge(a: dict, b: dict) -> dict:
    out = copy.deepcopy(a)
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def values_for(env: str | None = None, overrides: dict | None = None) -> dict:
    vals = yaml.safe_load((CHART / "values.yaml").read_text())
    if env:
        vals = deep_merge(vals, yaml.safe_load((VALUES_DIR / f"{env}.yaml").read_text()))
    return deep_merge(vals, overrides or {})


def render(values: dict, release: str = "pvh-app", namespace: str = "pvh") -> dict[str, list[dict]]:
    """-> {template file: [parsed YAML docs]}. Raises RenderError on any
    template error, including `fail` guards (message contains the guard text)."""
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(values, f)
        vpath = f.name
    r = subprocess.run(
        [str(_build()), str(CHART), vpath, release, namespace], capture_output=True, text=True
    )
    if r.returncode:
        raise RenderError(r.stderr.strip())
    out = {}
    for name, text in json.loads(r.stdout).items():
        docs = [d for d in yaml.safe_load_all(text) if d]
        out[name] = docs
    return out


def all_docs(rendered: dict[str, list[dict]]) -> list[dict]:
    return [d for docs in rendered.values() for d in docs]


def find(rendered: dict, kind: str, name: str | None = None) -> list[dict]:
    return [
        d
        for d in all_docs(rendered)
        if d.get("kind") == kind and (name is None or d["metadata"]["name"] == name)
    ]


# Realistic (fake) deploy-time inputs, as CI's values file + --set flags supply.
SAMPLE = {
    "image": {"registry": "123456789012.dkr.ecr.us-east-1.amazonaws.com", "tag": "abc1234"},
    "secrets": {
        "DATABASE_URL": "postgresql+asyncpg://avnadmin:p%40ss%2Fw@pg-pvh-proj.a.aivencloud.com:24321/defaultdb?ssl=require",
        "DATABASE_URL_SYNC": "postgresql+psycopg2://avnadmin:p%40ss%2Fw@pg-pvh-proj.a.aivencloud.com:24321/defaultdb?sslmode=require",
        "WEAVIATE_URL": "https://abc123.c0.us-east1.gcp.weaviate.cloud",
        "WEAVIATE_API_KEY": "wk",
        "QDRANT_URL": "https://q1.us-east-1-0.aws.cloud.qdrant.io:6333",
        "QDRANT_API_KEY": "qk",
    },
    "ingress": {"inboundCidrs": ["203.0.113.0/24"]},
    "env": {"KAFKA_BROKERS": "kafka-pvh-proj.a.aivencloud.com:24324"},
    "keycloak": {"db": {"host": "pg-pvh-proj.a.aivencloud.com"}},
    "keycloakSecrets": {"adminPassword": "x", "dbPassword": "y"},
}


def sample_values(env: str | None = "dev", overrides: dict | None = None) -> dict:
    return values_for(env, deep_merge(SAMPLE, overrides or {}))
