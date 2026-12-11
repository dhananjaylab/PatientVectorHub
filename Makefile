# PatientVectorHub — developer & operations workflow
#
# This is the Linux/macOS counterpart to scripts/dev.ps1 (Windows). Task
# names are kept 1:1 with dev.ps1's -Task values so `make dev` and
# `.\scripts\dev.ps1 -Task dev` do the same thing. New targets added for
# Phase 12 (terraform-*, helm-*, deploy-*) have no dev.ps1 equivalent yet —
# see infra/terraform/cluster/README.md for the Windows workflow for those.
#
# Reconstructed in Phase 12 (ADR-018 flagged this file as an unrecoverable
# [Binary file] marker blocking new targets) — verified against dev.ps1,
# docker-compose.yml, README.md, and ci.yml rather than re-guessed.

.PHONY: dev dev-lite stop clean logs \
        migrate migration seed setup-vector-stores kafka-topics vault-init \
        test-unit test-api-local test-integration test-load test-e2e test-security test-phi lint \
        terraform-init terraform-plan terraform-apply terraform-destroy terraform-fmt terraform-test \
        helm-lint helm-template deploy-dev deploy-staging deploy-prod \
        helm-repo-add storageclass-apply vault-install vault-status vault-teardown keycloak-port-forward \
        keda-install keda-status keda-teardown

SHELL := /bin/bash

# ── Local stack (mirrors dev.ps1) ──────────────────────────────────
dev:
	docker compose up -d
	@echo "Waiting for services to be healthy (up to 90s)..."
	@sleep 10
	@for svc in pvh-postgres pvh-redis pvh-weaviate pvh-vault pvh-kafka; do \
		echo "  Checking $$svc..."; \
		for i in $$(seq 1 18); do \
			status=$$(docker inspect --format='{{.State.Health.Status}}' $$svc 2>/dev/null || echo ""); \
			if [ "$$status" = "healthy" ]; then echo "  ok $$svc"; break; fi; \
			if [ $$i -eq 18 ]; then echo "  FAILED: $$svc not healthy after 90s"; exit 1; fi; \
			sleep 5; \
		done; \
	done
	@$(MAKE) vault-init
	@$(MAKE) migrate
	@$(MAKE) kafka-topics
	@$(MAKE) setup-vector-stores
	@$(MAKE) seed
	@echo ""
	@echo "  PatientVectorHub — Local Stack Ready"
	@echo "  FastAPI  -> http://localhost:8000/health"
	@echo "  Weaviate -> http://localhost:8080"
	@echo "  Qdrant   -> http://localhost:6333"
	@echo "  Vault    -> http://localhost:8200"
	@echo "  Keycloak -> http://localhost:8443"
	@echo "  Kafka    -> localhost:9092"
	@echo "  Embed    -> Hugging Face Inference Endpoint (ADR-012, not local)"

dev-lite:
	docker compose up -d postgres redis weaviate kafka vault
	@sleep 8
	@$(MAKE) vault-init
	@$(MAKE) migrate
	@$(MAKE) kafka-topics
	@$(MAKE) seed
	@echo "Lite stack ready (Keycloak + Qdrant skipped)"

stop:
	docker compose down

clean:
	docker compose down -v --remove-orphans

logs:
	docker compose logs -f --tail=50

migrate:
	cd api-gateway && python -m alembic upgrade head

migration:
	@read -p "Migration message: " msg; \
	cd api-gateway && python -m alembic revision --autogenerate -m "$$msg"

seed:
	python scripts/seed_data.py

setup-vector-stores:
	python scripts/setup_weaviate_schema.py
	python scripts/setup_qdrant_schema.py

kafka-topics:
	python scripts/create_kafka_topics.py

vault-init:
	bash scripts/vault_init.sh

# ── Tests ────────────────────────────────────────────────────────
test-unit:
	pytest tests/unit -v --tb=short

test-api-local:
	python scripts/test_local_api.py --base-url http://127.0.0.1:8000

test-integration:
	pytest tests/integration -v --tb=short -m integration

test-load:
	locust -f tests/load/locustfile.py --headless -u 50 -r 5 -t 5m --host http://localhost:8000

test-e2e:
	cd dashboard && npx playwright test

test-security:
	pytest api-gateway/tests/security -v --tb=short

test-phi:
	python scripts/phi_leak_scan.py tests/artifacts/ --min-score 0.5

lint:
	ruff check .
	cd dashboard && npx eslint src/ --ext .ts,.tsx

# ── Phase 12: infrastructure ────────────────────────────────────────
# Two-stack layout (see infra/terraform/README.md for why):
#   bootstrap/ — apply once, long-lived (state bucket, ECR, GitHub OIDC role)
#   cluster/   — apply per review window, destroyed after (VPC, EKS)
#
# Stage 12.2 correction: ADR-019 is ONE ephemeral EKS cluster, applied
# for a review window and `terraform destroy`-ed after — not a
# dev/staging/production promotion pipeline with three separate
# clusters. infra/terraform/cluster/envs/ only ever had dev.tfvars +
# backend-dev.hcl (Stage 12.1); staging/production equivalents were
# never built, and per ADR-020 they intentionally never will be unless
# a later stage decides this project actually needs separate
# environments. So: every terraform-* target below now always targets
# the one real "dev" env regardless of $(ENV) — $(ENV) only selects
# which infra/helm/values/<ENV>.yaml SHAPE (dev/staging/prod — same
# cluster, different replica counts and log level) to render or
# install. deploy-staging and deploy-prod still apply the SAME dev
# Terraform env for exactly this reason; only their Helm values differ.
ENV ?= dev
# Extra helm args for deploy-*, e.g. HELM_EXTRA="-f infra/helm/values/secrets.local.yaml" (Stage 12.5)
HELM_EXTRA ?=

terraform-init:
	cd infra/terraform/cluster && terraform init -backend-config=envs/backend-dev.hcl

terraform-fmt:
	cd infra/terraform && terraform fmt -recursive -check

terraform-plan:
	cd infra/terraform/cluster && terraform plan -var-file=envs/dev.tfvars -out=dev.tfplan

terraform-apply:
	cd infra/terraform/cluster && terraform apply dev.tfplan

terraform-destroy: vault-teardown keda-teardown
	@echo "This tears down the (one, ephemeral) EKS cluster + VPC. Bootstrap (state bucket, ECR, images) is untouched."
	cd infra/terraform/cluster && terraform destroy -var-file=envs/dev.tfvars

terraform-test:
	pytest infra/terraform/tests -v --tb=short

helm-template:
	helm template pvh-app infra/helm/pvh-app -f infra/helm/values/$(ENV).yaml

# Prints the ALB hostname once EKS Auto Mode has provisioned it (Stage 12.3).
ingress-hostname:
	kubectl -n pvh get ingress pvh-app-api-gateway -o jsonpath='{.status.loadBalancer.ingress[0].hostname}'; echo

# ── Stage 12.4: Vault (official chart, KMS auto-unseal) ─────────────────
AWS_REGION ?= us-east-1
# Vault 1.21.x; chart 0.34.x is Vault 2.0 (ADR-022)
VAULT_CHART_VERSION ?= 0.32.0

helm-repo-add:
	helm repo add hashicorp https://helm.releases.hashicorp.com
	helm repo update hashicorp

# Auto Mode has no default StorageClass; Vault's PVC needs this one.
storageclass-apply:
	kubectl apply -f infra/k8s/storageclass-pvh-gp3.yaml

# Must run BEFORE `helm install pvh-app` (its vault-bootstrap hook needs
# a running Vault). deploy-dev / deploy-staging call it.
vault-install: helm-repo-add storageclass-apply
	kubectl get namespace pvh >/dev/null 2>&1 || kubectl create namespace pvh
	helm upgrade --install vault hashicorp/vault --version $(VAULT_CHART_VERSION) \
		--namespace pvh -f infra/helm/values/vault.yaml \
		--set-string "server.serviceAccount.annotations.eks\.amazonaws\.com/role-arn=$$(cd infra/terraform/cluster && terraform output -raw vault_unseal_role_arn)" \
		--set-string server.extraEnvironmentVars.AWS_REGION=$(AWS_REGION) \
		--set-string server.extraEnvironmentVars.VAULT_AWSKMS_SEAL_KEY_ID=$$(cd infra/terraform/cluster && terraform output -raw vault_unseal_kms_key_arn) \
		--wait --timeout 5m

# Expect: Seal Type awskms, Sealed false once bootstrapped.
vault-status:
	kubectl -n pvh exec vault-0 -- vault status || true

# Delete Vault's PVC so the EBS volume is released BEFORE the cluster is
# destroyed (else it is orphaned and keeps billing). Also removes pvh-app so
# the ALB Auto Mode created is deleted before the VPC. Tolerant (-): the
# cluster may already be gone.
vault-teardown:
	-helm uninstall pvh-app --namespace pvh --wait
	-helm uninstall vault --namespace pvh --wait
	-kubectl -n pvh delete pvc -l app.kubernetes.io/name=vault --wait=true --timeout=3m

# ── Stage 12.6: KEDA (official chart) ────────────────────────────────────
# Chart 2.21.0 per the kedacore/charts README (2026-12-04) — verify current.
KEDA_CHART_VERSION ?= 2.21.0

# Must run BEFORE `helm install pvh-app`: the ScaledObject needs KEDA's CRDs.
keda-install:
	helm repo add kedacore https://kedacore.github.io/charts
	helm repo update kedacore
	helm upgrade --install keda kedacore/keda --version $(KEDA_CHART_VERSION) \
		--namespace keda --create-namespace -f infra/helm/values/keda.yaml --wait --timeout 5m

keda-status:
	kubectl -n keda get pods
	kubectl -n pvh get scaledobject,hpa

# After vault-teardown (pvh-app, and so the ScaledObject, is already gone).
keda-teardown:
	-helm uninstall keda --namespace keda --wait

# Admin console at http://localhost:8080 (keycloak.adminHostname). Keycloak is
# cluster-internal only (ADR-023); this is the only way in.
keycloak-port-forward:
	kubectl -n pvh port-forward svc/keycloak 8080:8080

helm-lint:
	helm lint infra/helm/pvh-app -f infra/helm/values/$(ENV).yaml

# All three deploy-* targets install into the SAME namespace (pvh) of
# the SAME ephemeral cluster Terraform's dev env manages — see this
# section's own header comment. Namespace corrected from the Stage
# 12.1 Makefile's "pvh-app" to "pvh": infra/terraform/cluster/
# pod_identity.tf's Vault Pod Identity association and every inherited
# infra/k8s/network-policies/*.yaml file are hardcoded to namespace
# "pvh" — installing into "pvh-app" silently left Vault's AWS
# permissions and all pod-to-pod traffic rules unapplied to anything
# actually running.
deploy-dev:
	$(MAKE) terraform-apply
	$(MAKE) vault-install
	$(MAKE) keda-install
	helm upgrade --install pvh-app infra/helm/pvh-app -f infra/helm/values/dev.yaml $(HELM_EXTRA) --namespace pvh --create-namespace --atomic --timeout 10m --wait

deploy-staging:
	$(MAKE) terraform-apply
	$(MAKE) vault-install
	$(MAKE) keda-install
	helm upgrade --install pvh-app infra/helm/pvh-app -f infra/helm/values/staging.yaml $(HELM_EXTRA) --namespace pvh --create-namespace --atomic --timeout 10m --wait

deploy-prod:
	@echo "Production deploys go through .github/workflows/deploy.yml (GitHub Environment approval gate)."
	@echo "This target is for a local break-glass deploy only — confirm with the on-call runbook first."
	helm upgrade --install pvh-app infra/helm/pvh-app -f infra/helm/values/prod.yaml $(HELM_EXTRA) --namespace pvh --create-namespace --atomic --timeout 10m --wait

# ── Stage 12.9: go-live checklist (docs/GO_LIVE_CHECKLIST.md, ADR-027) ───
# Repo-side readiness; fails on any FAIL. MANUAL items are listed, not failed.
golive-check:
	python scripts/golive_check.py

# Adds kubectl checks on the running cluster (namespace pvh).
golive-check-live:
	python scripts/golive_check.py --live

# Real-PHI gates against a value shape (ENV=dev|staging|prod). Expected to FAIL today.
golive-check-phi:
	python scripts/golive_check.py --target phi --values-env $(ENV)
