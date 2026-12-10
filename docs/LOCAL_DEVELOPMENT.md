# Local Development with Cloud-Hosted Services

This guide runs the API and dashboard on your Windows machine while keeping
the managed services configured in the repository-root `.env` in use. Keycloak,
Jaeger, and the development Vault run locally in Docker. Compose also starts a
local PostgreSQL container because the Keycloak container depends on it; the API
continues to use the database URL in `.env`.

Do not use real patient information in this development setup. The configured
embedding and LLM providers are external services. Keep `.env` and
`dashboard/.env.local` private; never paste their credential values into source
control, documentation, logs, or issue reports.

## 1. Check configuration

Use the existing root `.env`; do not replace it with `.env.example.cloud` if it
already contains the cloud endpoints and credentials you intend to use. Check
that these entries point to the intended development resources:

- Database: `DATABASE_URL` and `DATABASE_URL_SYNC`
- Cache: `REDIS_URL`
- Messaging: `KAFKA_BROKERS` and its security/certificate settings
- Vector stores: `VECTOR_BACKEND` and the matching Weaviate or Qdrant URL/key
- Storage and model providers: the R2, embedding, and LLM settings
- Local observability and secrets: `JAEGER_ENDPOINT=http://localhost:4317`,
  `VAULT_ADDR=http://localhost:8200`
- Local authentication: `AUTH_ENABLED=true` and
  `KEYCLOAK_BASE_URL=http://localhost:8443`

The Compose Keycloak service publishes container port 8080 as host port 8443.
The checked-in dashboard-local settings may still specify port 8080; change the
URL in `dashboard/.env.local` to `http://localhost:8443` as well. Keep its realm
and client ID aligned with the root `.env` (`patientvectorhub` and `pvh-spa`).
The API derives its Keycloak issuer and JWKS URLs from `KEYCLOAK_BASE_URL` and
`KEYCLOAK_REALM`, so those derived URLs must use the same local port.

Leave `ALLOW_REAL_PHI=false` and `PHI_BAA_ACKNOWLEDGED=false` for synthetic-data
development.

## 2. Start only the local supporting services

Start Docker Desktop, open PowerShell at the repository root, and run:

```powershell
docker compose up -d keycloak jaeger vault
docker compose ps
```

Compose also starts PostgreSQL as Keycloak's required database. The API still
uses `DATABASE_URL` from the root `.env`; the local PostgreSQL container is not
an automatic substitute for that setting.

Do not use `docker compose up -d` for this workflow. That starts the ingestion
workers as well, and they may connect to the cloud Kafka/Redis endpoints in
`.env` and consume shared messages. The API itself also connects to the
configured Kafka broker during startup.

Local service URLs:

| Service | URL |
| --- | --- |
| Keycloak realm | `http://localhost:8443/realms/patientvectorhub` |
| Jaeger UI | `http://localhost:16686` |
| Vault | `http://localhost:8200` |

The realm is imported from `infra/keycloak/realm.json` on Keycloak startup.
If the realm already exists and needs reconciling, see
[Keycloak Realm Import](../infra/keycloak/REALM_IMPORT_README.md).

## 3. Install and start the API

Install the Python dependencies as described in the root
[README](../README.md#install-dependencies). Then, from the repository root:

```powershell
.\venv-api-gateway\Scripts\Activate.ps1
Set-Location api-gateway
python -m alembic upgrade head
uvicorn src.main:app --reload --host 127.0.0.1 --port 8000
```

The migration command changes the database selected by `DATABASE_URL`. Run it
only after confirming that `.env` targets the intended non-production
development database. If that database is already migrated, it is safe to omit
the migration command.

The API startup requires a reachable Kafka broker using the configured
credentials and certificates. Its database readiness pool can fail without
preventing process startup, so check readiness rather than assuming startup
alone means every cloud dependency is reachable.

## 4. Start the dashboard

In another PowerShell window at the repository root, ensure
`dashboard/.env.local` has the local API and Keycloak settings:

```env
VITE_API_BASE_URL=/v1
VITE_AUTH_ENABLED=true
VITE_KEYCLOAK_URL=http://localhost:8443
VITE_KEYCLOAK_REALM=patientvectorhub
VITE_KEYCLOAK_CLIENT_ID=pvh-spa
```

Install dashboard dependencies and start Vite:

```powershell
Set-Location dashboard
npm ci
npm run dev
```

If you change a `VITE_` variable, restart the dashboard dev server for the
change to take effect.

## 5. Verify the app

- Dashboard: <http://localhost:5173>
- API health: <http://localhost:8000/health>
- API readiness: <http://localhost:8000/ready>
- API documentation: <http://localhost:8000/docs>
- Jaeger traces: <http://localhost:16686>

The dashboard uses the imported local Keycloak realm for login. Development
users and realm setup details are documented in the root
[README](../README.md#test-credentials). Do not use these development accounts
for real data.

## Stop the local services

Stop the API and dashboard with `Ctrl+C` in their respective terminals. Stop
the local containers without deleting their data volumes:

```powershell
docker compose stop keycloak jaeger vault postgres
```

Avoid `docker compose down -v` unless you explicitly intend to delete local
Compose data.

## Troubleshooting

- **Keycloak is unreachable or the dashboard shows a login error:** verify both
  `.env`'s `KEYCLOAK_BASE_URL` and `dashboard/.env.local`'s
  `VITE_KEYCLOAK_URL` use port `8443`; check `docker compose logs keycloak`.
- **API startup cannot connect to Kafka:** check that the cloud broker is
  reachable from your machine and that the Kafka credentials and certificate
  paths in `.env` are valid. The API uses the root `.env` even when launched
  from `api-gateway`.
- **Readiness reports a failed dependency:** inspect `/ready` and verify the
  configured database, Vault, and other required endpoints are reachable.
- **Jaeger shows no traces:** check `JAEGER_ENDPOINT` is
  `http://localhost:4317` and that the local Jaeger container is running.
- **Port already in use:** stop the conflicting process or adjust the relevant
  Compose port mapping and update the matching application URL.
