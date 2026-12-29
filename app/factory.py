"""Application factory: wires settings, DB, middleware, security headers, exception envelopes and routers."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__, models  # noqa: F401  (models registers tables)
from .config import Settings
from .db import Base, make_engine, make_sessionmaker
from .routers import ai, auth, commerce, crm, enterprise, marketing, public, vto
from .security import CircuitBreaker, OtpStore, RateLimiter

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(self), microphone=(), geolocation=(self)",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Aghigh-Platform": "aghighgold-platform",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    engine = make_engine(settings.database_url)
    Base.metadata.create_all(engine)
    if settings.database_url.startswith("sqlite"):
        trigger_sql = Path(__file__).resolve().parent.parent / "migrations" / "002_audit_immutable_sqlite.sql"
        if trigger_sql.exists():
            from sqlalchemy import text

            statements = [s.strip() for s in trigger_sql.read_text(encoding="utf-8").split("END;") if s.strip()]
            with engine.begin() as conn:
                for statement in statements:
                    stmt = statement if statement.rstrip().endswith("END;") else statement + " END;"
                    # skip pure comment chunks that contain no trigger
                    if "CREATE TRIGGER" in stmt:
                        conn.execute(text(stmt))
    SessionLocal = make_sessionmaker(engine)

    app = FastAPI(
        title="Aghigh Gold Platform API", version=__version__,
        docs_url=None if settings.env == "production" else "/docs",
        redoc_url=None, openapi_url=None if settings.env == "production" else "/openapi.json",
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.SessionLocal = SessionLocal
    app.state.limiter = RateLimiter()
    app.state.otp_store = OtpStore()
    app.state.breaker = CircuitBreaker(settings.circuit_breaker_threshold, settings.circuit_breaker_reset_seconds)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allow_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Session-Id"],
        expose_headers=["Retry-After", "X-Aghigh-Price-Visibility"],
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        if request.url.path.startswith("/api/") or request.url.path.startswith("/wp-json/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        detail = exc.detail
        if isinstance(detail, dict):
            content = {"ok": False, **detail}
        else:
            content = {"ok": False, "code": "HTTP_ERROR", "message": str(detail)}
        return JSONResponse(status_code=exc.status_code, content=jsonable_encoder(content), headers=getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"ok": False, "code": "VALIDATION_ERROR", "message": "ورودی نامعتبر است.", "errors": jsonable_encoder(exc.errors())},
        )

    static_ops = Path(__file__).resolve().parent.parent / "static" / "ops"
    if static_ops.exists():
        app.mount("/ops-static", StaticFiles(directory=str(static_ops)), name="ops-static")

        @app.get("/ops", include_in_schema=False)
        @app.get("/ops/", include_in_schema=False)
        def ops_console():
            return FileResponse(static_ops / "index.html", headers={"Cache-Control": "no-store"})

    @app.get("/", include_in_schema=False)
    def service_root():
        return {
            "ok": True, "service": "aghighgold-platform", "version": __version__, "tier": "api",
            "health": "/api/v1/health", "docs": None if settings.env == "production" else "/docs",
            "note": "Standalone Python backend. It is not a wrapper around an AI coding agent.",
        }

    app.include_router(auth.router)
    app.include_router(public.router)
    app.include_router(public.compat)
    app.include_router(commerce.router)
    app.include_router(enterprise.router)
    app.include_router(vto.router)
    app.include_router(ai.router)
    app.include_router(crm.router)
    app.include_router(marketing.router)
    return app
