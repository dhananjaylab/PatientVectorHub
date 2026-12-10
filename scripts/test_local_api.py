"""Non-destructive smoke test for every local API Gateway operation.

Run this while the API is listening:

    python scripts/test_local_api.py --base-url http://127.0.0.1:8000

The script uses OpenAPI as the source of truth, sends requests without
credentials, and expects protected operations to be rejected with 403. It
never creates keys, jobs, audit records, or queries.
"""

from __future__ import annotations

import argparse
import json
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

EXPECTED_OPERATIONS = {
    ("DELETE", "/v1/admin/api-keys/{key_id}"),
    ("GET", "/v1/admin/api-keys"),
    ("GET", "/v1/admin/users"),
    ("GET", "/v1/admin/vector-store/namespaces"),
    ("POST", "/v1/admin/api-keys"),
    ("GET", "/v1/audit/logs"),
    ("GET", "/v1/audit/logs/export"),
    ("POST", "/v1/audit/phi-reveal"),
    ("GET", "/v1/ingest/jobs"),
    ("GET", "/v1/ingest/jobs/{job_id}"),
    ("POST", "/v1/ingest/jobs"),
    ("POST", "/v1/query"),
    ("GET", "/health"),
    ("GET", "/ready"),
}

PUBLIC_ENDPOINTS = {
    "/docs": 200,
    "/openapi.json": 200,
    "/redoc": 200,
    "/health": 200,
    "/ready": 200,
    "/metrics": 200,
}


def _request(base_url: str, method: str, path: str, *, body: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"

    request = Request(
        f"{base_url.rstrip('/')}{path}",
        data=data,
        headers=headers,
        method=method,
    )
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, exc.read()


def _request_path(path: str) -> str:
    return path.replace("{key_id}", "test-id").replace("{job_id}", "test-job-id")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    failures: list[str] = []
    try:
        status, body = _request(args.base_url, "GET", "/openapi.json")
        if status != 200:
            raise RuntimeError(f"OpenAPI request returned HTTP {status}")
        schema = json.loads(body)
    except (OSError, URLError, json.JSONDecodeError, RuntimeError) as exc:
        print(f"FAIL: cannot load OpenAPI from {args.base_url}: {exc}", file=sys.stderr)
        return 1

    operations = {
        (method.upper(), path)
        for path, path_item in schema.get("paths", {}).items()
        for method in path_item
        if method.lower() in {"delete", "get", "patch", "post", "put"}
    }
    missing = EXPECTED_OPERATIONS - operations
    if missing:
        failures.append(f"OpenAPI is missing expected operations: {sorted(missing)}")

    for path, expected_status in PUBLIC_ENDPOINTS.items():
        try:
            status, _ = _request(args.base_url, "GET", path)
        except (OSError, URLError) as exc:
            failures.append(f"GET {path}: request failed: {exc}")
            continue
        if status != expected_status:
            failures.append(f"GET {path}: expected {expected_status}, got {status}")

    for method, path in sorted(operations):
        if path in {"/health", "/ready"}:
            continue
        request_path = _request_path(path)
        body = {} if method in {"POST", "PUT", "PATCH"} else None
        try:
            status, _ = _request(args.base_url, method, request_path, body=body)
        except (OSError, URLError) as exc:
            failures.append(f"{method} {path}: request failed: {exc}")
            continue
        if status != 403:
            failures.append(
                f"{method} {path}: expected unauthenticated 403, got {status}"
            )

    if failures:
        for failure in failures:
            print(f"FAIL: {failure}", file=sys.stderr)
        return 1

    print(f"PASS: {len(operations)} API operations are reachable and protected")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
