"""Security middleware: Bearer token auth, rate limiting, strict CORS, and security headers."""

from __future__ import annotations

import hmac
import logging
import os
import time
from collections import defaultdict, deque
from typing import Iterable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

logger = logging.getLogger(__name__)

ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "DELETE", "OPTIONS"})


def load_auth_token() -> str:
    """Load the required Bearer auth token from the environment.

    Fails closed (raises RuntimeError) if MCP_AUTH_TOKEN is unset or too short.
    Never falls back to a hardcoded literal secret.
    """
    token = os.getenv("MCP_AUTH_TOKEN", "").strip()
    if len(token) < 16:
        raise RuntimeError(
            "MCP_AUTH_TOKEN must be set in the environment and be at least 16 characters long."
        )
    return token


class SecurityMiddleware(BaseHTTPMiddleware):
    """Enforces Bearer authentication, sliding-window rate limiting, and security headers."""

    def __init__(
        self,
        app,
        *,
        auth_token: str,
        allowed_origins: Iterable[str],
        rate_limit_per_minute: int = 60,
    ) -> None:
        super().__init__(app)
        self._auth_token = auth_token
        self._allowed_origins = frozenset(allowed_origins)
        self._rate_limit = max(1, rate_limit_per_minute)
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _is_rate_limited(self, client_key: str) -> bool:
        now = time.monotonic()
        window_start = now - 60.0
        bucket = self._hits[client_key]
        while bucket and bucket[0] < window_start:
            bucket.popleft()
        if len(bucket) >= self._rate_limit:
            return True
        bucket.append(now)
        return False

    def _apply_security_headers(self, response: Response, origin: str | None) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if origin and origin in self._allowed_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, Accept, Mcp-Session-Id"
            )
        return response

    async def dispatch(self, request: Request, call_next) -> Response:
        origin = request.headers.get("origin")

        # 1. Strict HTTP method allow-list
        if request.method.upper() not in ALLOWED_HTTP_METHODS:
            return self._apply_security_headers(
                JSONResponse({"error": "Method not allowed"}, status_code=405),
                origin,
            )

        # 2. Strict CORS preflight handling (no wildcard)
        if request.method.upper() == "OPTIONS":
            if origin and origin not in self._allowed_origins:
                return self._apply_security_headers(
                    JSONResponse({"error": "Origin not allowed"}, status_code=403),
                    None,
                )
            return self._apply_security_headers(Response(status_code=204), origin)

        # 3. Unauthenticated lightweight health probe only
        if request.url.path == "/healthz" and request.method.upper() == "GET":
            return self._apply_security_headers(JSONResponse({"status": "ok"}), origin)

        # 4. Rate limiting per client IP
        client_ip = request.client.host if request.client else "unknown"
        if self._is_rate_limited(client_ip):
            logger.warning("Rate limit exceeded for client %s", client_ip)
            return self._apply_security_headers(
                JSONResponse({"error": "Too many requests"}, status_code=429),
                origin,
            )

        # 5. Constant-time Bearer token authentication
        auth_header = request.headers.get("authorization", "")
        scheme, _, provided = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not provided or not hmac.compare_digest(
            provided.strip(), self._auth_token
        ):
            logger.warning("Unauthorized MCP request from %s to %s", client_ip, request.url.path)
            return self._apply_security_headers(
                JSONResponse({"error": "Unauthorized"}, status_code=401),
                origin,
            )

        response = await call_next(request)
        return self._apply_security_headers(response, origin)
