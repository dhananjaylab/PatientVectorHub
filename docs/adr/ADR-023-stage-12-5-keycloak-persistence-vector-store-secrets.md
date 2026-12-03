# ADR-023: Stage 12.5 — Keycloak persistence, vector-store cloud wiring, secrets preflight

Status: Accepted (Stage 12.5). Builds on ADR-019/020/022.

## Decisions (user-confirmed)
1. **Keycloak = Deployment in the pvh-app chart** (26.8.2, production `start`, single replica, Recreate). `start --import-realm` seeds `files/realm.json` only when the realm is absent in the DB, so realm/users persist across cluster teardown. The old realm-import hook Job (which needed a running Keycloak, so could never work on a first install) and its bundled script are removed.
2. **Separate `keycloak` database** on the existing Aiven Postgres service (created once in the Aiven console; `sslmode=require`).
3. **Cluster-internal only**: Service `keycloak`, not on the ALB. `KC_HOSTNAME=http://keycloak:8080` fixes the token issuer, equal to `env.KEYCLOAK_BASE_URL` (tested). Admin console via `make keycloak-port-forward` (`KC_HOSTNAME_ADMIN=http://localhost:8080`). Browser login for the dashboard waits for a domain.
4. **Qdrant Cloud**: schema-setup hook Job, off by default (Qdrant is the DR store only), plus preflight check.

## Also changed
- **App wiring fix:** the chart never set `KEYCLOAK_BASE_URL` (app default `localhost:8443`) nor `AUTH_ENABLED` (default false), so the in-cluster API ran with auth off. Both now set.
- **Keycloak-only credentials** live in `keycloakSecrets` → their own Secret; they are NOT in the Secret that is envFrom'd into every app pod.
- **Preflight** (`preflight.enabled`, on in CI): render fails listing every empty required credential. Off by default so `helm lint` works.
- **CI secrets**: deploy.yml writes a values file from GitHub secrets (json.dump) and passes `-f`. Correction: `--set-string` does not protect values containing commas; earlier docs implied it did.
- **Qdrant script** now exits non-zero when setup is skipped or Qdrant is unreachable (it returned 0, so a hook Job would have "succeeded").
- **NetworkPolicies:** Keycloak egress to its DB port; setup-job egress now includes 6333/6334 (Qdrant Cloud is not on 443).
- Guard: chart refuses `ALLOW_REAL_PHI=true` while `keycloak.importRealm=true`.

## Unverified / limitations
- No helm/AWS/network access: static pytest only; `helm lint/template` not run.
- UNVERIFIED on 26.8.2: management port 9000 probe paths, `KC_HOSTNAME`/`KC_HOSTNAME_ADMIN` behaviour under port-forward, `KC_BOOTSTRAP_ADMIN_*` names. First window: check pod readiness and the admin console.
- Seeded realm has 7 users with the known password `test-password-123`, `sslRequired=none`; persists in Aiven once imported. The realm's clients have direct access grants off, so tokens come from the browser flow only.
- `sslmode=require` does not verify the Aiven CA; Aiven egress is 0.0.0.0/0:port (tightening is 12.7).
- Admin bootstrap env is a no-op once the master realm has an admin; rotating the password is manual.
- `30-observability.yaml` still names ingress-nginx; ALB health-check annotation unverified (carried over).
