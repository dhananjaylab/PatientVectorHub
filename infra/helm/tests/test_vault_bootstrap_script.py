"""Unit tests for files/vault_bootstrap.py with fake hvac + fake K8s API."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "pvh-app" / "files" / "vault_bootstrap.py"
spec = importlib.util.spec_from_file_location("vault_bootstrap", SCRIPT)
vb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vb)

ROOT, RECOVERY, APPTOK = "s.ROOTSECRET", "RECOVERYSECRET", "s.APPSECRET"


class FakeKube:
    def __init__(self, store=None):
        self.store = store or {}
        self.puts = []

    def get(self, name):
        return self.store.get(name)

    def put(self, name, data, labels=None):
        self.store[name] = dict(data)
        self.puts.append(name)


class _NS:  # tiny attribute namespace
    pass


class FakeVault:
    def __init__(self, initialised=False, sealed_polls=0, mounts=(), tokens=None):
        self.initialised, self.sealed_polls = initialised, sealed_polls
        self.mounts, self.keys, self.policies, self.token = set(mounts), set(), {}, None
        self.tokens = tokens if tokens is not None else {}
        self.created = []
        outer = self
        self.sys = _NS()
        self.sys.is_initialized = lambda: outer.initialised

        def init(**kw):
            assert kw == {"recovery_shares": 1, "recovery_threshold": 1}
            outer.initialised = True
            return {"root_token": ROOT, "recovery_keys": [RECOVERY]}

        self.sys.initialize = init

        def sealed():
            if outer.sealed_polls > 0:
                outer.sealed_polls -= 1
                return True
            return False

        self.sys.is_sealed = sealed
        self.sys.list_mounted_secrets_engines = lambda: {"data": {m: {} for m in outer.mounts}}
        self.sys.enable_secrets_engine = lambda t, path=None, options=None: outer.mounts.add(
            (path or t) + "/"
        )
        self.sys.create_or_update_policy = lambda name, policy: outer.policies.__setitem__(
            name, policy
        )
        self.secrets = _NS()
        self.secrets.transit = _NS()
        self.secrets.transit.create_key = lambda name, key_type: outer.keys.add((name, key_type))
        self.auth = _NS()
        self.auth.token = _NS()

        def create(**kw):
            outer.created.append(kw)
            return {"auth": {"client_token": APPTOK}}

        self.auth.token.create = create


def run(vault, kube, tokens=None):
    def factory(url, token=None):
        if token is None:
            return vault
        c = _NS()
        c.auth = _NS()
        c.auth.token = _NS()

        def lookup():
            if token not in (tokens or {}):
                raise RuntimeError("bad token")
            return {"data": {"policies": tokens[token]}}

        c.auth.token.lookup_self = lookup
        return c

    env = {
        "VAULT_ADDR": "http://vault:8200",
        "VAULT_TRANSIT_KEY": "phi-key",
        "VAULT_POLICY_NAME": "pvh-app",
        "VAULT_TOKEN_PERIOD": "768h",
        "VAULT_INIT_SECRET": "r-init",
        "VAULT_TOKEN_SECRET": "r-token",
        "POD_NAMESPACE": "pvh",
    }
    return vb.main(env=env, client_factory=factory, kube=kube, sleep=lambda s: None)


def test_fresh_vault_full_bootstrap():
    v, k = FakeVault(sealed_polls=2), FakeKube()
    assert run(v, k) == 0
    assert k.store["r-init"] == {"root_token": ROOT, "recovery_key": RECOVERY}
    assert k.store["r-token"] == {"VAULT_TOKEN": APPTOK}
    assert {"transit/", "secret/"} <= v.mounts
    assert ("phi-key", "aes256-gcm96") in v.keys
    assert (
        "transit/encrypt/phi-key" in v.policies["pvh-app"]
        and "transit/decrypt/phi-key" in v.policies["pvh-app"]
    )
    assert v.created[0]["period"] == "768h" and v.created[0]["no_parent"] is True
    assert v.token == ROOT
    # init secret written BEFORE the token secret (root token must not be lost)
    assert k.puts.index("r-init") < k.puts.index("r-token")


def test_rerun_is_idempotent_and_keeps_valid_token():
    k = FakeKube({"r-init": {"root_token": ROOT}, "r-token": {"VAULT_TOKEN": APPTOK}})
    v = FakeVault(initialised=True, mounts={"transit/", "secret/"})
    run(v, k, tokens={APPTOK: ["default", "pvh-app"]})
    assert v.created == [] and k.puts == []


def test_invalid_stored_token_is_reminted():
    k = FakeKube({"r-init": {"root_token": ROOT}, "r-token": {"VAULT_TOKEN": "s.OLD"}})
    v = FakeVault(initialised=True, mounts={"transit/", "secret/"})
    run(v, k, tokens={})
    assert len(v.created) == 1 and k.store["r-token"]["VAULT_TOKEN"] == APPTOK


def test_token_without_app_policy_is_not_accepted():
    k = FakeKube({"r-init": {"root_token": ROOT}, "r-token": {"VAULT_TOKEN": "s.X"}})
    v = FakeVault(initialised=True, mounts={"transit/", "secret/"})
    run(v, k, tokens={"s.X": ["default"]})
    assert len(v.created) == 1


def test_initialised_without_init_secret_fails_clearly():
    with pytest.raises(SystemExit) as e:
        run(FakeVault(initialised=True), FakeKube())
    assert "re-created" in str(e.value)


def test_never_seals_forever_times_out():
    v = FakeVault(initialised=True, sealed_polls=10**9)
    k = FakeKube({"r-init": {"root_token": ROOT}})
    # make the monotonic clock jump so the 300s timeout elapses quickly
    t = iter(range(0, 100000, 100))
    orig = vb.time.monotonic
    vb.time.monotonic = lambda: next(t)
    try:
        with pytest.raises(SystemExit) as e:
            run(v, k)
    finally:
        vb.time.monotonic = orig
    assert "auto-unseal" in str(e.value)


def test_no_secret_values_are_logged(capsys):
    run(FakeVault(), FakeKube())
    out = capsys.readouterr().out
    for secret in (ROOT, RECOVERY, APPTOK):
        assert secret not in out


def test_policy_matches_vault_init_sh():
    sh = Path(__file__).resolve().parents[3] / "infra/scripts/vault_init.sh"
    if not sh.exists():
        pytest.skip("vault_init.sh absent")
    t = sh.read_text()
    for needle in [
        "transit/encrypt/phi-key",
        "transit/decrypt/phi-key",
        "secret/data/llm/+",
        "secret/data/db/+",
    ]:
        assert needle in t and needle in vb.policy_text("phi-key")
