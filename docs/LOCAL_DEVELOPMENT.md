# Local Development with Cloud-Hosted Services

This guide runs the API and dashboard on Windows while keeping the managed
services configured in the repository-root `.env` in use. Keycloak, Jaeger,
Vault, Prometheus, and Grafana can run locally. Prometheus and Grafana are
documented as native Windows processes so they do not conflict with other
projects' Docker containers or Grafana installations.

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

## 2. Start the local supporting services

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

### 2.1 Configure Keycloak

Keycloak is available at `http://localhost:8443`. The Compose service imports
`infra/keycloak/realm.json`, which creates the `patientvectorhub` realm and the
`pvh-spa` public client.

Use these settings consistently:

| Setting | Local value |
| --- | --- |
| Keycloak base URL | `http://localhost:8443` |
| Realm | `patientvectorhub` |
| SPA client ID | `pvh-spa` |
| API issuer | `http://localhost:8443/realms/patientvectorhub` |

Set the following in the repository-root `.env`:

```env
AUTH_ENABLED=true
KEYCLOAK_BASE_URL=http://localhost:8443
KEYCLOAK_REALM=patientvectorhub
KEYCLOAK_CLIENT_ID=pvh-spa
```

Set the matching dashboard values in `dashboard/.env.local`:

```env
VITE_AUTH_ENABLED=true
VITE_KEYCLOAK_URL=http://localhost:8443
VITE_KEYCLOAK_REALM=patientvectorhub
VITE_KEYCLOAK_CLIENT_ID=pvh-spa
```

The development realm uses synthetic users only. Use the credentials documented
in the root [README](../README.md#test-credentials); do not use those accounts
with real patient data.

### 2.2 Configure Jaeger

The local Jaeger container exposes:

- UI: `http://localhost:16686`
- OTLP gRPC receiver: `localhost:4317`
- OTLP HTTP receiver: `localhost:4318`

Set the API's OTLP endpoint in the repository-root `.env`:

```env
JAEGER_ENDPOINT=http://localhost:4317
OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4317
```

After generating API traffic, open Jaeger and select the PatientVectorHub
service from the service dropdown. If no traces appear, verify that the API is
running and that `JAEGER_ENDPOINT` is loaded from the repository-root `.env`.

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
# Terminal 2
python scripts/test_local_api.py --base-url http://127.0.0.1:8000
## 3.1 Test all API endpoints locally

The API has three test layers. Use them in this order:

1. **Route behavior without external services** — runs every router's success,
   validation, authorization, and error cases with mocked database and
   infrastructure dependencies:

   ```powershell
   .\venv-api-gateway\Scripts\Activate.ps1
   pytest api-gateway/tests/unit api-gateway/tests/security -v
   ```

2. **Live local smoke test** — with the API running on port 8000, discover the
   operations from `/openapi.json` and verify that every operation is reachable
   and rejects an unauthenticated request. This check is non-destructive: it
   does not create API keys, ingestion jobs, audit records, or queries.

   ```powershell
   python scripts/test_local_api.py --base-url http://127.0.0.1:8000
   ```

   The equivalent Make target is:

   ```powershell
   make test-api-local
   ```

3. **Live integration tests** — exercise PostgreSQL, Kafka, and vector-store
   behavior with the local stack. Run these only after the supporting services
   are healthy and the test database is explicitly configured:

   ```powershell
   pytest api-gateway/tests/integration -v -m integration
   ```

The smoke test intentionally checks authorization failures rather than
successful protected operations. To test successful authenticated flows,
use the synthetic users in the root [README](../README.md#test-credentials)
through the dashboard or Keycloak's token endpoint, and use only synthetic
patient data. Never run mutating endpoint tests against a database that
contains real PHI.

## 4. Start Prometheus locally

Download the Windows Prometheus release and extract it to a stable directory,
for example `C:\prometheus-3.16.0.windows-amd64`. Create or update its
`prometheus.yml` with this local scrape configuration:

```yaml
global:
  scrape_interval: 15s
  evaluation_interval: 15s

scrape_configs:
  - job_name: pvh-api-gateway
    static_configs:
      - targets: ["127.0.0.1:8000"]
        labels:
          service: api-gateway
```

Validate and start Prometheus from an elevated or regular PowerShell window:

```powershell
Set-Location C:\prometheus-3.16.0.windows-amd64
.\promtool.exe check config .\prometheus.yml
.\prometheus.exe --config.file="C:\prometheus-3.16.0.windows-amd64\prometheus.yml" --web.listen-address="127.0.0.1:9090"
```

Keep this terminal open while using Prometheus. Verify:

- Prometheus UI: <http://localhost:9090>
- Target status: <http://localhost:9090/targets>
- The `pvh-api-gateway` target should be **UP**.
- The API metrics endpoint should be available at
  <http://localhost:8000/metrics>.

The repository's Docker-oriented [Prometheus configuration](../infra/prometheus/prometheus.yml)
uses `host.docker.internal:8000` for container-based runs. Use
`127.0.0.1:8000` for the native Windows process above.

## 5. Start an isolated Grafana locally

Do not run a second Grafana process with the installed default configuration
while another Grafana service is using port 3000. A separate instance with its
own database, logs, plugins, and provisioning directory avoids changing another
project's Grafana setup.

Create the PatientVectorHub directories:

```powershell
New-Item -ItemType Directory -Force C:\Grafana\PatientVectorHub\data
New-Item -ItemType Directory -Force C:\Grafana\PatientVectorHub\logs
New-Item -ItemType Directory -Force C:\Grafana\PatientVectorHub\plugins
New-Item -ItemType Directory -Force C:\Grafana\PatientVectorHub\provisioning\datasources
New-Item -ItemType Directory -Force C:\Grafana\PatientVectorHub\provisioning\dashboards
```

Create `C:\Grafana\PatientVectorHub.ini`:

```ini
[paths]
data = C:/Grafana/PatientVectorHub/data
logs = C:/Grafana/PatientVectorHub/logs
plugins = C:/Grafana/PatientVectorHub/plugins
provisioning = C:/Grafana/PatientVectorHub/provisioning

[server]
http_addr = 127.0.0.1
http_port = 3002
domain = localhost
root_url = http://localhost:3002/

[security]
allow_embedding = true

[auth.anonymous]
enabled = true
org_role = Viewer

[plugins]
preinstall_disabled = true
disable_plugins = grafana-assistant-app
```

The anonymous Viewer setting is suitable only for local development. Do not
use it for a shared or internet-accessible Grafana instance.

Start Grafana in a terminal:

```powershell
Set-Location "C:\Program Files\GrafanaLabs\grafana\bin"
.\grafana.exe server --homepath "C:\Program Files\GrafanaLabs\grafana" --config "C:\Grafana\PatientVectorHub.ini"
```

Keep this terminal open. Open <http://localhost:3002>. A fresh database creates
the default `admin` account and prompts for a new password on first login. Use
the password stored in this Grafana database if it has already been initialized.

Do not modify `C:\Program Files\GrafanaLabs\grafana\conf\defaults.ini`; it
belongs to the Grafana installation and may be shared by other projects.

### 5.1 Add the Prometheus datasource

In Grafana:

1. Open **Connections → Data sources**.
2. Select **Add data source → Prometheus**.
3. Set URL to `http://localhost:9090`.
4. Set authentication to **No authentication**.
5. Leave TLS/client certificate settings disabled.
6. Select **Save & test**.

The datasource URL must use `localhost` because Grafana is a native Windows
process. The repository's provisioning file uses `http://prometheus:9090`,
which is correct only when Grafana runs in Docker on the Compose network.

### 5.2 Import the PatientVectorHub dashboard

In Grafana:

1. Open **Dashboards → New → Import**.
2. Upload [pvh-overview.json](../infra/grafana/dashboards/pvh-overview.json).
3. Select the local Prometheus datasource.
4. Select **Import**.

The dashboard's UID is `pvh-overview`. The dashboard page embeds panel IDs 1,
2, 3, 4, and 9, so those panel IDs must remain unchanged. If Grafana reports a
UID conflict, remove or rename the conflicting dashboard before importing this
one again.

### 5.3 Configure the dashboard to use the local Grafana

Add this to `dashboard/.env.local`:

```env
VITE_GRAFANA_URL=http://localhost:3002
```

Restart Vite after changing any `VITE_` variable.

## 6. Start the dashboard

In another PowerShell window at the repository root, ensure
`dashboard/.env.local` has the local API and Keycloak settings:

```env
VITE_API_BASE_URL=/v1
VITE_AUTH_ENABLED=true
VITE_KEYCLOAK_URL=http://localhost:8443
VITE_KEYCLOAK_REALM=patientvectorhub
VITE_KEYCLOAK_CLIENT_ID=pvh-spa
VITE_GRAFANA_URL=http://localhost:3002
```

Install dashboard dependencies and start Vite:

```powershell
Set-Location dashboard
npm ci
npm run dev
```

If you change a `VITE_` variable, restart the dashboard dev server for the
change to take effect.

## 7. Verify the app

- Dashboard: <http://localhost:5173>
- API health: <http://localhost:8000/health>
- API readiness: <http://localhost:8000/ready>
- API documentation: <http://localhost:8000/docs>
- Prometheus: <http://localhost:9090>
- Prometheus targets: <http://localhost:9090/targets>
- Grafana: <http://localhost:3002>
- Jaeger traces: <http://localhost:16686>

The dashboard uses the imported local Keycloak realm for login. Development
users and realm setup details are documented in the root
[README](../README.md#test-credentials). Do not use these development accounts
for real data.

Verify the monitoring path:

1. Generate at least one API request.
2. Confirm `pvh-api-gateway` is **UP** in Prometheus.
3. Open the `pvh-overview` dashboard in Grafana and confirm the panels query the
   local Prometheus datasource.
4. Open the dashboard's **Monitoring** page and confirm the five embedded panels
   load without a `Dashboard not found` or `Refused to connect` error.
5. Open Jaeger and confirm traces appear for the API service.

## Stop the local services

Stop the API and dashboard with `Ctrl+C` in their respective terminals. Stop
the local containers without deleting their data volumes:

```powershell
docker compose stop keycloak jaeger vault postgres
```

Avoid `docker compose down -v` unless you explicitly intend to delete local
Compose data.

Stop native Prometheus and Grafana with `Ctrl+C` in their terminals. If the
Grafana Windows service is installed for another project, leave it running on
its own port; do not stop it merely to run this isolated PatientVectorHub
instance.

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
- **Prometheus target is DOWN:** confirm the API is listening on
  `127.0.0.1:8000`, `/metrics` responds, and the native Prometheus config uses
  `127.0.0.1:8000` rather than a Docker-only hostname.
- **Grafana says Dashboard not found:** import
  `infra/grafana/dashboards/pvh-overview.json` into the Grafana instance on port
  3002 and confirm its UID is `pvh-overview`.
- **Grafana says Refused to connect:** confirm `allow_embedding = true`,
  `VITE_GRAFANA_URL=http://localhost:3002`, and that Vite was restarted after
  the environment change.
- **Grafana plugin errors mention the Assistant:** the local configuration
  disables `grafana-assistant-app`. Remove the plugin from the instance's
  plugins directory only if it is not needed by another project; this
  PatientVectorHub instance uses a separate plugin directory.
- **Grafana provisioning directories are missing:** the native instance can be
  configured through the UI. If using file provisioning, create the
  `provisioning/datasources` and `provisioning/dashboards` directories and use
  Windows paths rather than Docker paths such as `/var/lib/grafana/dashboards`.
- **Port already in use:** stop the conflicting process or adjust the relevant
  Compose port mapping and update the matching application URL.
