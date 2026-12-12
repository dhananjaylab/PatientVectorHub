"""
PatientVectorHub — API Gateway
FastAPI application factory.

Phase 1: health endpoints, structured logging, exception handling.
Phase 2: DB session (db/session.py, db/crud.py), full core schema.
Phase 3: Keycloak JWT + API-key middleware, RBAC guards, first protected
         router (admin — api keys, users).
Phase 4: ingest router + Kafka producer.
Phase 7: query router — see routers/query.py. Mounted the same phase it
         was built, matching this file's own precedent for admin_router
         (Phase 3) and ingest_router_module.router (Phase 4) — the
         "Phase 8+ routers" comment that used to sit below bundled query
         in with audit; audit genuinely is later-phase (compliance work),
         query was not — see docs/adr/ADR-014-rag-query-engine.md.
Phase 8: audit router (routers/audit.py) mounted — this is the router
         the "Phase 8+ routers" comment actually named. Also wires in
         the in-process rate limiter (middleware/rate_limit.py) —
         app.state.limiter and a RateLimitExceeded exception handler
         producing this codebase's standard error envelope instead of
         slowapi's own default plain-text 429 body. See
         docs/adr/ADR-015-inprocess-rate-limiting-audit-admin-completion.md.

FIX (post-merge validation): the previous version of this file had TWO
`yield` statements in `lifespan()` — one after starting the Kafka
producer, a second one after a stray "API Gateway ready" log line. An
`@asynccontextmanager`-wrapped generator must yield EXACTLY ONCE,
matching the ASGI lifespan protocol's single startup/shutdown pair.
Reproduced concretely by driving the raw ASGI lifespan protocol
(lifespan.startup -> lifespan.shutdown) against this exact pattern:
Starlette's routing.py raises `RuntimeError: generator didn't stop` in
`__aexit__` on shutdown, reported to the ASGI server as
`lifespan.shutdown.failed`. Worse, because the real cleanup code
(db_pool.close(), dispose_engine()) sat AFTER the second yield, it was
unreachable dead code — never ran on any real shutdown, not just an
error case. This version has a single yield; startup runs before it,
shutdown runs after it, and the fix was re-verified by driving the same
ASGI lifespan sequence and confirming `lifespan.shutdown.complete` with
the cleanup code actually reached.
"""

import logging
import uuid
from contextlib import asynccontextmanager

from aiokafka import AIOKafkaProducer
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from .config import normalize_asyncpg_pool_url, settings
from .errors import PVHError, pvh_exception_handler
from .logging_config import configure_logging
from .middleware.rate_limit import limiter, rate_limit_exceeded_handler
from .observability import configure_tracing, metrics_endpoint, metrics_middleware
from .routers import ingest as ingest_router_module
from .routers import query as query_router_module
from .routers.admin import router as admin_router
from .routers.audit import router as audit_router
from .routers.health import router as health_router
from .vault_client import require_vault_or_fail_closed

configure_logging(settings.LOG_LEVEL)

log = logging.getLogger(__name__)


def _kafka_producer_kwargs() -> dict:
    """Build AIOKafkaProducer kwargs from settings, matching the same
    SASL/SSL handling as ingestion/src/workers/kafka_config.py.
    """
    kwargs: dict = {
        "bootstrap_servers": settings.KAFKA_BROKERS,
        "security_protocol": getattr(settings, "KAFKA_SECURITY_PROTOCOL", "PLAINTEXT"),
    }
    if getattr(settings, "KAFKA_USERNAME", "") and getattr(settings, "KAFKA_PASSWORD", ""):
        kwargs.update(
            sasl_mechanism=getattr(settings, "KAFKA_SASL_MECHANISM", "PLAIN"),
            sasl_plain_username=settings.KAFKA_USERNAME,
            sasl_plain_password=settings.KAFKA_PASSWORD,
        )
    # aiokafka takes `ssl_context` (an ssl.SSLContext), NOT a bare
    # `ssl_cafile` string — see ingestion/src/workers/kafka_config.py's
    # docstring for the concrete TypeError this avoids.
    cafile = getattr(settings, "KAFKA_SSL_CAFILE", "")
    certfile = getattr(settings, "KAFKA_SSL_CERTFILE", "")
    keyfile = getattr(settings, "KAFKA_SSL_KEYFILE", "")
    if cafile or certfile:
        from aiokafka.helpers import create_ssl_context

        kwargs["ssl_context"] = create_ssl_context(
            cafile=cafile or None,
            certfile=certfile or None,
            keyfile=keyfile or None,
        )
    return kwargs


# ── Lifespan ──────────────────────────────────────────────────────────────────
@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info(
        "Starting PatientVectorHub API Gateway",
        extra={"environment": settings.ENVIRONMENT, "version": "1.0.0"},
    )

    # Lightweight asyncpg pool used ONLY by /ready's "SELECT 1" liveness
    # check. Deliberately separate from db/session.py's SQLAlchemy async
    # engine (which every tenant-scoped route uses via get_tenant_session())
    # — this pool never runs app.tenant_id-scoped queries, so it doesn't
    # need to exist per-request and can be a single small shared pool.
    try:
        import asyncpg

        app.state.db_pool = await asyncpg.create_pool(
            normalize_asyncpg_pool_url(settings.DATABASE_URL),
            min_size=1,
            max_size=5,
            command_timeout=5,
        )
        log.info("Postgres readiness pool ready")
    except Exception as e:
        # Non-fatal — /ready reports "not_initialized" rather than crashing
        # app startup. Matches the existing graceful-degradation pattern in
        # routers/health.py.
        log.warning("Postgres readiness pool unavailable at startup: %s", e)
        app.state.db_pool = None

    # Phase 10 (Security): lazy hvac.Client — construction alone makes no
    # network call (verified directly in vault_client.py's own tests), so
    # this is safe to set unconditionally even when Vault isn't reachable
    # yet; routers/health.py's /ready already calls
    # vault.sys.read_health_status() defensively for exactly that case.
    from .vault_client import get_vault_client

    app.state.vault = get_vault_client()

    # Fail-closed: when ALLOW_REAL_PHI is set, boot must not proceed
    # unless Vault is actually reachable and phi-key actually exists —
    # see vault_client.py's module docstring for why this is the
    # opposite posture from the rate limiter's deliberate fail-open one.
    require_vault_or_fail_closed(allow_real_phi=settings.ALLOW_REAL_PHI)

    # Phase 4: Kafka producer, consumed by routers/ingest.py via
    # request.app.state.kafka.
    import logging

    aiokafka_log = logging.getLogger("aiokafka")
    prev_level = aiokafka_log.level
    aiokafka_log.setLevel(logging.DEBUG)
    app.state.kafka = AIOKafkaProducer(**_kafka_producer_kwargs())
    try:
        await app.state.kafka.start()
    except Exception:
        log.exception(
            "Kafka producer start failed (protocol=%s, brokers=%s, cafile=%s, certfile=%s)",
            settings.KAFKA_SECURITY_PROTOCOL,
            settings.KAFKA_BROKERS,
            settings.KAFKA_SSL_CAFILE,
            settings.KAFKA_SSL_CERTFILE,
        )
        raise
    finally:
        aiokafka_log.setLevel(prev_level)
    log.info("Kafka producer started", extra={"brokers": settings.KAFKA_BROKERS})

    log.info("API Gateway ready", extra={"routes": len(app.routes)})

    yield  # <-- single yield point; app serves requests while suspended here

    log.info("Shutting down...")
    if getattr(app.state, "kafka", None):
        await app.state.kafka.stop()
    if getattr(app.state, "db_pool", None):
        await app.state.db_pool.close()
    from .db.session import dispose_engine

    await dispose_engine()
    log.info("Shutdown complete")


# ── Request ID middleware ──────────────────────────────────────────────────────
async def request_id_middleware(request: Request, call_next):
    req_id = request.headers.get("X-Request-ID", str(uuid.uuid4()))
    request.state.request_id = req_id
    response = await call_next(request)
    response.headers["X-Request-ID"] = req_id
    return response


# ── App factory ───────────────────────────────────────────────────────────────
def create_app() -> FastAPI:
    app = FastAPI(
        title="PatientVectorHub API",
        description=(
            "HIPAA-compliant enterprise RAG platform for 1.5B patient documents. "
            "Multi-tenant, OpenID Connect secured, OpenAI-embedding powered."
        ),
        version="1.0.0",
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )

    # ── Rate limiting (Phase 8 / ADR-015) ───────────────────────────────────
    # Static singleton, not per-request state — safe to set directly here
    # rather than inside lifespan() (nothing about it needs an await or
    # per-worker-process async setup, unlike the DB pool / Kafka producer
    # above). Every @limiter.limit(...) decorator across routers/ingest.py,
    # query.py, admin.py, and audit.py shares this one instance.
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)  # type: ignore

    # ── Exception handlers ────────────────────────────────────────────────────
    app.add_exception_handler(PVHError, pvh_exception_handler)  # type: ignore

    @app.exception_handler(404)
    async def not_found(request: Request, exc) -> JSONResponse:
        return JSONResponse(
            {
                "error": {
                    "code": "NOT_FOUND",
                    "message": f"{request.url.path} not found",
                }
            },
            status_code=404,
        )

    @app.exception_handler(500)
    async def internal(request: Request, exc) -> JSONResponse:
        log.error("Unhandled exception", extra={"path": str(request.url)})
        return JSONResponse(
            {
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "An unexpected error occurred",
                }
            },
            status_code=500,
        )

    # ── Middleware (last added = first executed) ───────────────────────────────
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Keycloak + API-key auth context middleware — populates request.state
    # for middleware/rbac.py's require_role()/require_min_role() guards.
    # Only mounted when AUTH_ENABLED=true (local dev default: false, so
    # Phase 2/3 work doesn't require a running Keycloak container).
    if settings.AUTH_ENABLED:
        from .middleware.auth import KeycloakJWTMiddleware

        app.add_middleware(
            KeycloakJWTMiddleware,
            jwks_url=settings.KEYCLOAK_JWKS_URL,
            issuer=getattr(settings, "KEYCLOAK_ISSUER", None),
            public_paths=frozenset(
                {
                    "/health",
                    "/ready",
                    "/docs",
                    "/redoc",
                    "/openapi.json",
                    "/metrics",
                }
            ),
        )

    # Phase 10 fix (found while wiring AuditLogMiddleware below, not
    # cosmetic): request_id_middleware used to be added BEFORE
    # KeycloakJWTMiddleware, which made it more INNER — meaning it never
    # ran at all when KeycloakJWTMiddleware short-circuited with an early
    # 401 (no call_next()). Every auth failure was therefore shipped with
    # no X-Request-ID response header and no request.state.request_id.
    # Moved here (after auth, so more OUTER — runs before it) fixes that:
    # request_id_middleware's "before" half now always runs first,
    # regardless of what auth decides.
    app.middleware("http")(request_id_middleware)

    # Phase 10 (Observability): records pvh_http_requests_total /
    # pvh_http_request_duration_seconds for literally every response —
    # positioned outermost of all so it observes 401/403/429s too, not
    # just 2xx. See observability.py's own docstring for the route-
    # template-vs-raw-path cardinality reasoning.
    if settings.METRICS_ENABLED:
        app.middleware("http")(metrics_middleware)

    # Phase 10 (Security): AuditLogMiddleware — see that module's
    # docstring for why it sits here (needs request.state.request_id,
    # populated by request_id_middleware just above, and
    # request.state.tenant_id, populated by KeycloakJWTMiddleware when
    # auth succeeds) and for the RLS-driven reason it only ever writes
    # 403s to audit_logs, never bare 401s.
    from .middleware.audit_log import AuditLogMiddleware

    app.add_middleware(AuditLogMiddleware)

    # ── Routers ───────────────────────────────────────────────────────────────
    app.include_router(health_router)
    app.include_router(admin_router, prefix="/v1/admin", tags=["Admin"])
    app.include_router(ingest_router_module.router, prefix="/v1/ingest", tags=["Ingestion"])
    app.include_router(query_router_module.router, prefix="/v1/query", tags=["Query"])
    app.include_router(audit_router, prefix="/v1/audit", tags=["Audit"])

    # ── Observability (Phase 10) ─────────────────────────────────────────────
    # /metrics was already whitelisted in KeycloakJWTMiddleware's
    # public_paths above (and in the pre-Phase-10 default_public_paths in
    # middleware/auth.py) before this route existed to whitelist.
    if settings.METRICS_ENABLED:
        app.add_api_route("/metrics", metrics_endpoint, methods=["GET"], include_in_schema=False)

    configure_tracing(app)  # no-op when TRACING_ENABLED=false

    return app


app = create_app()
