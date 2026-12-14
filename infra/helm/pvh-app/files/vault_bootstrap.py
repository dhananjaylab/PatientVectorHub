"""Stage 12.4 (ADR-022): one-shot, idempotent Vault bootstrap.

Runs as a Helm pre-install/pre-upgrade hook Job. Steps (each safe to re-run):
  1. wait for Vault to answer
  2. initialise if needed (auto-unseal => RECOVERY key, not unseal keys) and
     IMMEDIATELY store root token + recovery key in a K8s Secret
  3. wait until unsealed (KMS auto-unseal)
  4. enable transit + kv-v2, create the Transit phi-key
  5. write the app policy
  6. mint a periodic orphan token for the app unless the stored one is valid
  7. store it in a K8s Secret (key VAULT_TOKEN) read by the app via envFrom

Secret values are never printed. The root token in <release>-vault-init is a
break-glass credential acceptable ONLY for the synthetic-data review cluster
(guarded by ALLOW_REAL_PHI vs vault.ephemeral in the chart).
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"


def log(msg: str) -> None:
    print(f"[vault-bootstrap] {msg}", flush=True)


class KubeSecrets:
    """Minimal in-cluster Secret client (no kubernetes package needed)."""

    def __init__(
        self,
        namespace: str,
        host: str | None = None,
        token: str | None = None,
        ca: str | None = None,
    ):
        self.ns = namespace
        self.base = (
            host
            or f"https://{os.environ['KUBERNETES_SERVICE_HOST']}:{os.environ.get('KUBERNETES_SERVICE_PORT', '443')}"
        )
        if token:
            self.token = token
        else:
            with open(f"{SA_DIR}/token", encoding="utf-8") as token_file:
                self.token = token_file.read().strip()
        self.ctx = ssl.create_default_context(cafile=ca or f"{SA_DIR}/ca.crt")

    def _req(self, method: str, name: str | None, body: dict | None = None):
        path = f"/api/v1/namespaces/{self.ns}/secrets" + (f"/{name}" if name else "")
        req = urllib.request.Request(
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, context=self.ctx, timeout=15) as r:
            return json.load(r)

    def get(self, name: str) -> dict | None:
        try:
            obj = self._req("GET", name)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            raise
        return {k: base64.b64decode(v).decode() for k, v in (obj.get("data") or {}).items()}

    def put(self, name: str, data: dict, labels: dict | None = None) -> None:
        body = {
            "apiVersion": "v1",
            "kind": "Secret",
            "metadata": {"name": name, "namespace": self.ns, "labels": labels or {}},
            "type": "Opaque",
            "stringData": data,
        }
        try:
            existing = self._req("GET", name)
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise
            self._req("POST", None, body)
            return
        body["metadata"]["resourceVersion"] = existing["metadata"]["resourceVersion"]
        self._req("PUT", name, body)


def policy_text(transit_key: str) -> str:
    # Mirrors infra/scripts/vault_init.sh's `pvh-app` policy.
    return f"""
path "transit/encrypt/{transit_key}" {{ capabilities = ["update"] }}
path "transit/decrypt/{transit_key}" {{ capabilities = ["update"] }}
path "secret/data/llm/+" {{ capabilities = ["read"] }}
path "secret/data/db/+" {{ capabilities = ["read"] }}
"""


def wait_until(fn, what: str, timeout: int, sleep=time.sleep, interval: float = 3.0):
    deadline = time.monotonic() + timeout
    last = None
    while True:
        try:
            if fn():
                return
        except Exception as e:  # noqa: BLE001 - connection errors while Vault starts
            last = type(e).__name__
        if time.monotonic() >= deadline:
            raise SystemExit(f"timed out waiting for {what} (last error: {last})")
        sleep(interval)


def ensure_initialised(client, kube: KubeSecrets, init_secret: str, labels: dict) -> str:
    """Returns the root token."""
    if not client.sys.is_initialized():
        log("Vault not initialised; initialising (recovery_shares=1, recovery_threshold=1)")
        res = client.sys.initialize(recovery_shares=1, recovery_threshold=1)
        # Store BEFORE doing anything else: this is the only time they exist.
        kube.put(
            init_secret,
            {
                "root_token": res["root_token"],
                "recovery_key": (res.get("recovery_keys") or [""])[0],
            },
            labels,
        )
        log(f"stored root token + recovery key in Secret {init_secret}")
        return res["root_token"]
    existing = kube.get(init_secret)
    if not existing or not existing.get("root_token"):
        raise SystemExit(
            f"Vault is already initialised but Secret {init_secret} has no root_token. "
            "Cannot continue; this review cluster's Vault must be re-created "
            "(make vault-teardown && make vault-install)."
        )
    return existing["root_token"]


def ensure_engines_and_key(client, transit_key: str) -> None:
    mounts = (client.sys.list_mounted_secrets_engines().get("data") or {}).keys()
    if "transit/" not in mounts:
        client.sys.enable_secrets_engine("transit")
        log("enabled transit engine")
    if "secret/" not in mounts:
        client.sys.enable_secrets_engine("kv", path="secret", options={"version": "2"})
        log("enabled kv-v2 at secret/")
    # Creating an existing key is a no-op in Vault, so this is idempotent.
    client.secrets.transit.create_key(name=transit_key, key_type="aes256-gcm96")
    log(f"transit key '{transit_key}' present")


def token_is_valid(client_factory, addr: str, token: str, policy: str) -> bool:
    try:
        c = client_factory(url=addr, token=token)
        info = c.auth.token.lookup_self()["data"]
        return policy in (info.get("policies") or [])
    except Exception:  # noqa: BLE001
        return False


def main(env=None, client_factory=None, kube: KubeSecrets | None = None, sleep=time.sleep) -> int:
    env = os.environ if env is None else env
    if client_factory is None:
        import hvac  # lazy: installed by the Job's init container

        client_factory = hvac.Client
    addr = env["VAULT_ADDR"]
    transit_key = env.get("VAULT_TRANSIT_KEY", "phi-key")
    policy = env.get("VAULT_POLICY_NAME", "pvh-app")
    period = env.get("VAULT_TOKEN_PERIOD", "768h")
    init_secret = env["VAULT_INIT_SECRET"]
    token_secret = env["VAULT_TOKEN_SECRET"]
    labels = {"app.kubernetes.io/part-of": "patientvectorhub"}
    kube = kube or KubeSecrets(env["POD_NAMESPACE"])

    client = client_factory(url=addr)
    wait_until(lambda: client.sys.is_initialized() in (True, False), "Vault to answer", 300, sleep)
    root = ensure_initialised(client, kube, init_secret, labels)
    wait_until(
        lambda: not client.sys.is_sealed(),
        "Vault to auto-unseal (check the KMS key / Vault IRSA role)",
        300,
        sleep,
    )

    client.token = root
    ensure_engines_and_key(client, transit_key)
    client.sys.create_or_update_policy(name=policy, policy=policy_text(transit_key))
    log(f"policy '{policy}' written")

    stored = (kube.get(token_secret) or {}).get("VAULT_TOKEN")
    if stored and token_is_valid(client_factory, addr, stored, policy):
        log("existing app token is valid; keeping it")
        return 0
    auth = client.auth.token.create(
        policies=[policy], period=period, no_parent=True, renewable=True, display_name="pvh-app"
    )["auth"]
    kube.put(token_secret, {"VAULT_TOKEN": auth["client_token"]}, labels)
    log(f"minted periodic app token (period {period}) into Secret {token_secret}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
