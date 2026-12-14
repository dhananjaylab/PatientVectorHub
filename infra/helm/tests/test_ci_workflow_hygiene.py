"""ci.yml hygiene: unquoted `pkg>=x` in a shell `pip install` is a redirection (version ignored,
stray `=x` file created). Also keeps local Terraform artefacts out of git."""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
BARE = re.compile(r'(?<![\w"\'\[\],<>=.-])[A-Za-z0-9_.-]+(?:\[[^\]]+\])?[<>]=?[0-9]')


def test_pip_install_specifiers_are_quoted_in_ci():
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    bad = []
    in_pip = False
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith("pip install"):
            in_pip = True
        if in_pip and BARE.search(re.sub(r'"[^"]*"', "", s)):
            bad.append(n)
        in_pip = in_pip and s.endswith("\\")
    assert not bad, f"unquoted version specifiers (shell redirection) at ci.yml lines {bad}"


def test_gitignore_covers_terraform_local_artefacts():
    gi = (ROOT / ".gitignore").read_text().splitlines()
    for pat in ("*.tfplan", "*.tfstate", ".terraform/", "certs/"):
        assert pat in gi


@pytest.mark.skipif(not (ROOT / ".git").exists(), reason="not a git checkout")
def test_no_terraform_state_or_plans_tracked():
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True
    ).stdout.split()
    assert not [f for f in out if f.endswith((".tfplan", ".tfstate", ".tfstate.backup"))]
