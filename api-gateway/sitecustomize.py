"""Register sibling service sources under the package names used by api-gateway."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _register_package(source_dir: Path, package_name: str) -> None:
    init_file = source_dir / "__init__.py"
    spec = importlib.util.spec_from_file_location(
        package_name,
        init_file,
        submodule_search_locations=[str(source_dir)],
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {package_name} from {init_file}")

    package = importlib.util.module_from_spec(spec)
    sys.modules[package_name] = package
    spec.loader.exec_module(package)


_register_package(ROOT / "rag-engine" / "src", "rag_engine")
_register_package(ROOT / "vector-store" / "src", "vector_store")
