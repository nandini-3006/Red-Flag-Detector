"""Human Support Dashboard server (Milestone 3): serves the dashboard's static files and proxies its API calls.

Responsibility:
- Serve the single-page dashboard (static/index.html, css, js). No build step.
- Forward /api/<path> from the browser to the FastAPI support API (BACKEND_URL/api/v1/support/<path>) and
  attach SUPPORT_API_KEY on the server side, so the key never reaches the browser. Only the support API is
  reachable through this proxy; the dashboard never talks to PostgreSQL.
- The browser chooses the acting agent (X-Support-Agent, demo-level); the backend enforces every permission.
Caller: the browser (dashboard UI); started by `python dashboard/server.py` or the `dashboard` compose service.

Settings (environment variables):
  BACKEND_URL      FastAPI base URL                 default http://localhost:8000 (compose: http://api:8000)
  SUPPORT_API_KEY  same value as the API's key      required; without it every /api call returns 503
  DASHBOARD_HOST   bind address                     default 127.0.0.1 (compose: 0.0.0.0 inside the container)
  DASHBOARD_PORT   port                             default 8080
  BACKEND_TIMEOUT  seconds per backend call         default 15
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

STATIC_DIR = Path(__file__).resolve().parent / "static"
BACKEND_URL = os.environ.get("BACKEND_URL", "http://localhost:8000").rstrip("/")
SUPPORT_API_KEY = os.environ.get("SUPPORT_API_KEY", "").strip()
TIMEOUT = float(os.environ.get("BACKEND_TIMEOUT", "15"))
MAX_BODY = 64 * 1024

_PATH_RE = re.compile(r"^[a-z0-9/_-]{1,120}$")
_AGENT_RE = re.compile(r"^[a-z0-9._-]{1,64}$")

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # Revalidate static files on every load so an upgraded dashboard is never mixed with cached old modules.
    "Cache-Control": "no-cache",
}


def _json(status: int, detail: str) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"})


def _forward(method: str, url: str, body: bytes | None, agent: str) -> tuple[int, bytes, str]:
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("X-Support-Key", SUPPORT_API_KEY)
    req.add_header("X-Support-Agent", agent)
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "application/json")
    except urllib.error.HTTPError as exc:  # 4xx / 5xx from FastAPI: pass the status and detail through
        return exc.code, exc.read(), exc.headers.get("Content-Type", "application/json")


async def proxy(request: Request) -> Response:
    if not SUPPORT_API_KEY:
        return _json(503, "SUPPORT_API_KEY is not configured for the dashboard server.")
    path = request.path_params["path"]
    if not _PATH_RE.match(path) or ".." in path:
        return _json(404, "Not Found")
    agent = request.headers.get("x-support-agent", "").strip().lower()
    if not _AGENT_RE.match(agent):
        return _json(403, "Choose a support agent first.")
    body = None
    if request.method in ("POST", "PATCH"):
        body = await request.body()
        if len(body) > MAX_BODY:
            return _json(413, "Request too large")
        try:
            json.loads(body or b"{}")
        except ValueError:
            return _json(400, "Body must be JSON")
        body = body or b"{}"
    url = f"{BACKEND_URL}/api/v1/support/{path}"
    if request.url.query:
        url += "?" + request.url.query
    try:
        status, content, ctype = await run_in_threadpool(_forward, request.method, url, body, agent)
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
        return _json(502, f"The backend API is unreachable at {BACKEND_URL}.")
    if "json" not in ctype:  # never pass HTML error pages from upstream proxies to the UI
        return _json(status if status >= 400 else 502, f"Unexpected backend response (HTTP {status}).")
    return Response(content, status_code=status, media_type="application/json", headers={"Cache-Control": "no-store"})


async def index(request: Request) -> Response:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


async def healthz(request: Request) -> Response:
    return JSONResponse({"status": "ok", "backend_url": BACKEND_URL, "support_key_configured": bool(SUPPORT_API_KEY)})


class SecurityHeaders:
    """Pure ASGI middleware: adds SECURITY_HEADERS (CSP, no framing, nosniff) to every response."""

    def __init__(self, app) -> None:
        self.app = app
        self.extra = [(k.lower().encode(), v.encode()) for k, v in SECURITY_HEADERS.items()]

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                present = {k.lower() for k, _ in message.get("headers", [])}
                message["headers"] = list(message.get("headers", [])) + [(k, v) for k, v in self.extra if k not in present]
            await send(message)

        await self.app(scope, receive, send_with_headers)


def create_app() -> Starlette:
    return Starlette(
        routes=[
            Route("/", index),
            Route("/healthz", healthz),
            Route("/api/{path:path}", proxy, methods=["GET", "POST", "PATCH"]),
            Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
        ],
        middleware=[Middleware(SecurityHeaders)],
    )


app = create_app()

if __name__ == "__main__":
    uvicorn.run(
        app,
        host=os.environ.get("DASHBOARD_HOST", "127.0.0.1"),
        port=int(os.environ.get("DASHBOARD_PORT", "8080")),
        proxy_headers=False,
    )
