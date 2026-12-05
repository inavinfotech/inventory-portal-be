import json
import logging
import os
import re
import time
from collections import OrderedDict, deque
from threading import Lock
from typing import Awaitable, Callable, Dict, List, Optional

from fastapi import APIRouter, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

try:
    from dotenv import load_dotenv
    load_dotenv(override=False)
except ImportError:
    pass


class BoundedRateLimitMiddleware(BaseHTTPMiddleware):
    """Memory-bounded sliding-window rate limiter (prevents unbounded dict leaks)."""

    def __init__(self, app, requests_per_minute: int = 300, max_buckets: int = 10_000):
        super().__init__(app)
        self.rpm = requests_per_minute
        self.max_buckets = max_buckets
        self._buckets: "OrderedDict[str, deque]" = OrderedDict()
        self._lock = Lock()

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if path.endswith(("/health", "/ready", "/docs", "/openapi.json")):
            return await call_next(request)

        client_ip = request.client.host if request.client else "unknown"
        now = time.monotonic()
        cutoff = now - 60.0

        with self._lock:
            dq = self._buckets.get(client_ip)
            if dq is None:
                dq = deque()
                self._buckets[client_ip] = dq
            else:
                self._buckets.move_to_end(client_ip)

            while dq and dq[0] < cutoff:
                dq.popleft()

            if len(dq) >= self.rpm:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded. Please retry shortly."},
                )
            dq.append(now)

            while len(self._buckets) > self.max_buckets:
                self._buckets.popitem(last=False)

        return await call_next(request)


def _normalize_origin(origin: str) -> str:
    cleaned = origin.strip()
    return "*" if cleaned == "*" else cleaned.rstrip("/")


def parse_cors_origins(extra_origins: Optional[List[str]] = None) -> List[str]:
    env_val = os.getenv("CORS_ORIGINS") or os.getenv("ALLOWED_ORIGINS") or ""
    origins: List[str] = []
    if env_val.strip():
        raw = env_val.strip()
        if raw.startswith("["):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    origins.extend(_normalize_origin(str(o)) for o in parsed if str(o).strip())
            except Exception:
                pass
        else:
            origins.extend(_normalize_origin(o) for o in raw.split(",") if o.strip())

    if extra_origins:
        for o in extra_origins:
            normalized = _normalize_origin(o)
            if not normalized:
                continue
            if normalized == "*" and origins:
                continue
            if normalized not in origins:
                origins.append(normalized)

    if not origins:
        origins = [
            "http://localhost:5173",
            "http://localhost:5174",
            "http://localhost:3000",
            "http://127.0.0.1:5173",
        ]
    return origins


def apply_standard_middleware(
    app: FastAPI,
    *,
    cors_origins: Optional[List[str]] = None,
    rate_limit_rpm: int = 300,
) -> None:
    """Attach GZip compression, safe CORS, bounded rate-limit, and safe 500 handler."""
    origins = parse_cors_origins(cors_origins)
    allow_creds = "*" not in origins
    has_localhost = any(
        o.startswith(("http://localhost", "https://localhost", "http://127.0.0.1", "https://127.0.0.1"))
        for o in origins
    )
    origin_regex = (
        r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"
        if (has_localhost and allow_creds)
        else None
    )

    app.add_middleware(GZipMiddleware, minimum_size=500)
    app.add_middleware(BoundedRateLimitMiddleware, requests_per_minute=rate_limit_rpm)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_origin_regex=origin_regex,
        allow_credentials=allow_creds,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Total-Count"],
    )

    @app.exception_handler(Exception)
    async def _safe_exception_handler(request: Request, exc: Exception):
        logging.getLogger("portal.middleware").exception(
            "Unhandled exception on %s %s", request.method, request.url.path
        )
        headers: Dict[str, str] = {}
        origin = request.headers.get("origin")
        if origin:
            if not allow_creds:
                headers["Access-Control-Allow-Origin"] = "*"
            elif origin in origins or (origin_regex and re.match(origin_regex, origin)):
                headers["Access-Control-Allow-Origin"] = origin
                headers["Access-Control-Allow-Credentials"] = "true"
                headers["Vary"] = "Origin"
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error"},
            headers=headers,
        )


def create_health_router(service_name: str, db_check: Optional[Callable[[], Awaitable[bool] | bool]] = None) -> APIRouter:
    router = APIRouter(tags=["Health"])

    @router.get("/health")
    async def health():
        return {"status": "ok", "service": service_name}

    @router.get("/ready")
    async def ready():
        db_ok = True
        if db_check is not None:
            try:
                res = db_check()
                if hasattr(res, "__await__"):
                    db_ok = bool(await res)
                else:
                    db_ok = bool(res)
            except Exception:
                db_ok = False
        return JSONResponse(
            status_code=200 if db_ok else 503,
            content={"status": "ready" if db_ok else "degraded", "service": service_name, "database": db_ok},
        )

    return router

