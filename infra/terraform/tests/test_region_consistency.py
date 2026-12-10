"""One region for the whole platform (Stage 12 validation).

Found during validation: bootstrap's default region had been changed to
ap-south-1 while the cluster stack, its S3 backend config, the Makefile and
all workflows still said us-east-1. Terraform needs the backend `region` to
match the bucket's region, and every ECR step must look where the repos are.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TF = ROOT / "infra" / "terraform"


def _default(tf_file: Path, var: str) -> str:
    text = tf_file.read_text()
    m = re.search(rf'variable "{var}" \{{(.*?)\n\}}', text, re.S)
    assert m, f"{var} not found in {tf_file}"
    d = re.search(r'default\s*=\s*"([^"]+)"', m.group(1))
    assert d, f"{var} has no default"
    return d.group(1)


def _regions() -> dict[str, str]:
    out = {
        "bootstrap default": _default(TF / "bootstrap/variables.tf", "aws_region"),
        "cluster default": _default(TF / "cluster/variables.tf", "aws_region"),
        "dev.tfvars": re.search(
            r'^aws_region\s*=\s*"([^"]+)"', (TF / "cluster/envs/dev.tfvars").read_text(), re.M
        ).group(1),
        "backend-dev.hcl": re.search(
            r'^region\s*=\s*"([^"]+)"', (TF / "cluster/envs/backend-dev.hcl").read_text(), re.M
        ).group(1),
        "Makefile": re.search(
            r"^AWS_REGION \?= (\S+)", (ROOT / "Makefile").read_text(), re.M
        ).group(1),
    }
    for wf, pattern in (
        ("deploy.yml", r"^  AWS_REGION: (\S+)"),
        ("terraform.yml", r"^  AWS_REGION: (\S+)"),
    ):
        out[wf] = re.search(pattern, (ROOT / ".github/workflows" / wf).read_text(), re.M).group(1)
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    publish = ci[ci.index("  publish-images:") :]
    out["ci.yml publish-images"] = re.search(r"aws-region:\s*(\S+)", publish).group(1)
    return out


def test_every_region_setting_agrees():
    regions = _regions()
    assert len(set(regions.values())) == 1, f"region split: {regions}"


def test_region_is_us_east_1():
    # The user's decision at validation time (all of Phase 12 in us-east-1).
    assert set(_regions().values()) == {"us-east-1"}
