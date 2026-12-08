# 02 — Deploy and rollback

## Deploy
Actions -> **Deploy** (`.github/workflows/deploy.yml`). Inputs: environment, optional SHA.
It refuses to run unless: started from `main`, the SHA is on `main`, `ci.yml` succeeded for that SHA, and both images (`pvh-api`, `pvh-workers`) exist for it. After `helm upgrade --atomic --wait` it smoke-tests `/health` and `/ready`.

Images are built once by CI on push to `main` (`publish-images`) and promoted by SHA; deploying never builds. If `publish-images` is red or skipped, there is nothing to deploy for that SHA.

## Automatic rollback
`--atomic` rolls the release back if the upgrade does not become Ready within 10 minutes. Check:
```
helm -n pvh history pvh-app
kubectl -n pvh get pods
```
Pre-upgrade hooks (Vault bootstrap, DB migrate) run **before** the new pods; a failed hook fails the upgrade and nothing changes.

## Manual rollback (bad release that went Ready)
Preferred: run **Deploy** again with the last good SHA (it passes the same gates).
Fast path: `helm -n pvh rollback pvh-app <revision>` (pick the revision from `helm history`).

## Database migrations are not rolled back
`job-db-migrate` runs forward only. Rolling the image back leaves the schema at the newer version. Before shipping a destructive migration, make sure the previous image still runs against it, or fix forward.

## Production
`make deploy-prod` is a local break-glass path only (it skips the verify gates). Use it only when GitHub Actions is unavailable, and note why in the incident record.
