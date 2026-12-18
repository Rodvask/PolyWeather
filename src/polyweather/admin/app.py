"""FastAPI application for the PolyWeather admin console.

The API is read-only. The React/Vite build is served from ``web/admin/dist`` in
production; in development, Vite proxies ``/api`` to this process.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, unquote, urlparse

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as FastAPIPath
from fastapi.encoders import jsonable_encoder
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from psycopg.rows import dict_row
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware

from polyweather.admin.config import AdminConfig
from polyweather.admin.security import AdminAuth
from polyweather.admin.store import (
    HISTORY_LIMIT,
    ORDER_LIMIT_MAX,
    AdminStore,
    Mode,
    OrderAction,
    OrderStatus,
)
from polyweather.admin.today import TodayStore

PACKAGE_VERSION = version("polyweather")
WEB_DIST = Path(
    os.getenv(
        "POLYWEATHER_ADMIN_DIST",
        str(Path(__file__).resolve().parents[3] / "web" / "admin" / "dist"),
    ),
).resolve()
LOGIN_WINDOW_S = 15 * 60
LOGIN_MAX_FAILURES = 5
logger = logging.getLogger("polyweather.admin")


def _safe_next(value: str | None) -> str:
    if not value:
        return "/"
    decoded = unquote(value)
    if "\\" in decoded or any(ord(char) < 32 for char in decoded):
        return "/"
    if not decoded.startswith("/") or decoded.startswith("//"):
        return "/"
    parsed = urlparse(decoded)
    if parsed.scheme or parsed.netloc:
        return "/"
    return value


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if not origin:
        return True
    return urlparse(origin).netloc == request.headers.get("host", "")


class LoginRequest(BaseModel):
    password: str = Field(min_length=1, max_length=512)
    next: str = "/"


def create_app(
    config: AdminConfig | None = None,
    *,
    store_factory: Any | None = None,
) -> FastAPI:
    config = config or AdminConfig.from_env()
    config.validate()
    auth = AdminAuth(config)
    app = FastAPI(
        title="PolyWeather Admin API",
        version=PACKAGE_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.config = config
    app.state.auth = auth
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.state.started_at = datetime.now(UTC)
    app.state.login_failures: dict[str, list[float]] = {}

    def store_dependency() -> Iterator[AdminStore]:
        if store_factory is not None:
            store = store_factory()
            try:
                yield store
            finally:
                close = getattr(store, "close", None)
                if close:
                    close()
            return
        conn = psycopg.connect(
            config.dsn,
            autocommit=True,
            row_factory=dict_row,
            connect_timeout=5,
            options="-c statement_timeout=20000",
        )
        try:
            yield AdminStore(conn)
        finally:
            conn.close()

    def _rate_limited(request: Request) -> bool:
        key = request.client.host if request.client else "unknown"
        now = time.monotonic()
        failures = [
            stamp for stamp in app.state.login_failures.get(key, []) if now - stamp < LOGIN_WINDOW_S
        ]
        app.state.login_failures[key] = failures
        return len(failures) >= LOGIN_MAX_FAILURES

    def _record_failure(request: Request) -> None:
        key = request.client.host if request.client else "unknown"
        app.state.login_failures.setdefault(key, []).append(time.monotonic())

    def _meta() -> dict[str, Any]:
        return {
            "version": PACKAGE_VERSION,
            "mode_label": config.mode_label,
            "auth_required": config.auth_required,
            "session_hours": config.session_hours,
        }

    def _is_public(path: str) -> bool:
        return (
            path == "/healthz"
            or path == "/readyz"
            or path == "/api/v1/meta"
            or path == "/api/v1/auth/login"
            or path == "/favicon.svg"
            or path == "/robots.txt"
            or path.startswith("/assets/")
        )

    @app.middleware("http")
    async def security_and_auth(request: Request, call_next: Any) -> Response:
        path = request.url.path
        response: Response
        if path == "/login":
            if auth.is_authenticated(request):
                next_path = _safe_next(request.query_params.get("next"))
                response = RedirectResponse(next_path, status_code=303)
            else:
                response = await call_next(request)
        elif not _is_public(path):
            if not auth.is_authenticated(request):
                if path.startswith("/api/"):
                    response = JSONResponse({"detail": "Unauthorized"}, status_code=401)
                else:
                    target = path
                    if request.url.query:
                        target += f"?{request.url.query}"
                    response = RedirectResponse(
                        f"/login?next={quote(target, safe='')}",
                        status_code=303,
                    )
            else:
                request.state.admin_authenticated = True
                response = await call_next(request)
        else:
            response = await call_next(request)
        if path.startswith("/api/"):
            logger.info("%s %s -> %s", request.method, path, response.status_code)
        return _security_headers(response, path)

    def _security_headers(response: Response, path: str) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(), microphone=(), geolocation=()",
        )
        if config.cookie_secure:
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        if path.startswith("/api/") or path in {"/healthz", "/readyz"}:
            response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; "
            "form-action 'self'",
        )
        return response

    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, exc: psycopg.Error) -> Response:
        logger.error(
            "database error on %s %s",
            request.method,
            request.url.path,
            exc_info=exc,
        )
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": "Database unavailable"}, status_code=503)
        return HTMLResponse("Database unavailable", status_code=503)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        if request.url.path.startswith("/api/"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return HTMLResponse(str(exc.detail), status_code=exc.status_code)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok", "service": "polyweather-admin"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> Response:
        try:
            with psycopg.connect(config.dsn, connect_timeout=2) as conn:
                conn.execute("SELECT 1")
        except psycopg.Error as exc:
            logger.error("readiness database check failed", exc_info=exc)
            return JSONResponse(
                {"status": "unavailable", "detail": "Database unavailable"},
                status_code=503,
            )
        return JSONResponse({"status": "ready"})

    @app.get("/api/v1/meta", include_in_schema=False)
    def meta() -> dict[str, Any]:
        return _meta()

    @app.get("/api/v1/auth/me", include_in_schema=False)
    def me() -> dict[str, Any]:
        return {**_meta(), "authenticated": True}

    @app.post("/api/v1/auth/login", include_in_schema=False)
    def login(request: Request, payload: LoginRequest) -> Response:
        if not _same_origin(request):
            return JSONResponse({"detail": "Cross-origin login rejected"}, status_code=403)
        if _rate_limited(request):
            return JSONResponse(
                {"detail": "Too many attempts. Wait a few minutes and try again."},
                status_code=429,
                headers={"Retry-After": str(LOGIN_WINDOW_S)},
            )
        if not auth.verify_password(payload.password):
            _record_failure(request)
            return JSONResponse({"detail": "Invalid password."}, status_code=401)
        key = request.client.host if request.client else "unknown"
        app.state.login_failures.pop(key, None)
        response = JSONResponse({"next": _safe_next(payload.next)})
        auth.set_session_cookie(response)
        return response

    @app.post("/api/v1/auth/logout", include_in_schema=False)
    def logout(request: Request) -> Response:
        if not _same_origin(request):
            return JSONResponse({"detail": "Cross-origin logout rejected"}, status_code=403)
        response = JSONResponse({"ok": True})
        auth.clear_session_cookie(response)
        return response

    def _send(payload: dict[str, Any]) -> JSONResponse:
        return JSONResponse(jsonable_encoder(payload))

    @app.get("/api/v1/summary", tags=["read"])
    def summary(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.summary(mode, datetime.now(UTC)))

    @app.get("/api/v1/events", tags=["read"])
    def events(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.events(mode, datetime.now(UTC)))

    @app.get("/api/v1/positions", tags=["read"])
    def positions(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.positions(mode, datetime.now(UTC)))

    @app.get("/api/v1/orders", tags=["read"])
    def orders(
        mode: Mode = "paper",
        city: Annotated[str | None, Query(min_length=1, max_length=80)] = None,
        action: OrderAction | None = None,
        status: OrderStatus | None = None,
        limit: Annotated[int, Query(ge=1, le=ORDER_LIMIT_MAX)] = HISTORY_LIMIT,
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(
            store.orders(
                mode,
                datetime.now(UTC),
                city=city,
                action=action,
                status=status,
                limit=limit,
            ),
        )

    @app.get("/api/v1/performance", tags=["read"])
    def performance(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.performance(mode, datetime.now(UTC)))

    @app.get("/api/v1/journal", tags=["read"])
    def journal(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.journal(mode, datetime.now(UTC)))

    @app.get("/api/v1/system", tags=["read"])
    def system(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.system(mode, datetime.now(UTC)))

    def today_dependency(
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> TodayStore:
        return TodayStore(store.conn)

    @app.get("/api/v1/today", tags=["read"])
    def today(
        today_store: TodayStore = Depends(today_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(today_store.context(datetime.now(UTC)))

    @app.get("/api/v1/events/{event_id}/observations", tags=["read"])
    def event_observations(
        event_id: Annotated[str, FastAPIPath(min_length=1, max_length=120)],
        today_store: TodayStore = Depends(today_dependency),  # noqa: B008
    ) -> JSONResponse:
        payload = today_store.observations(event_id, datetime.now(UTC))
        if payload is None:
            raise HTTPException(status_code=404, detail="Unknown event")
        return _send(payload)

    @app.get("/api/v1/strategy", tags=["read"])
    def strategy(
        mode: Mode = "paper",
        store: AdminStore = Depends(store_dependency),  # noqa: B008
    ) -> JSONResponse:
        return _send(store.strategy(mode, datetime.now(UTC)))

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        if WEB_DIST.is_dir():
            candidate = (WEB_DIST / full_path).resolve()
            if candidate.is_file() and candidate.is_relative_to(WEB_DIST):
                headers = None
                if full_path.startswith("assets/"):
                    headers = {"Cache-Control": "public, max-age=31536000, immutable"}
                return FileResponse(candidate, headers=headers)
            index = WEB_DIST / "index.html"
            if index.is_file():
                return FileResponse(
                    index,
                    headers={"Cache-Control": "no-store"},
                )
        return HTMLResponse(
            "<h1>PolyWeather admin UI is not built</h1>"
            "<p>Run <code>npm ci && npm run build</code> in <code>web/admin</code> "
            "or start Vite with <code>npm run dev</code>.</p>",
            status_code=503,
        )

    return app
