"""Link service: creates and reads short links (see docs/adr/ADR-001)."""

import html
import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from prometheus_client import CollectorRegistry
from prometheus_fastapi_instrumentator import Instrumentator, metrics
from pydantic import BaseModel

from link_service.store import LinkStore
from link_service.validation import InvalidURLError, validate_url

# Request time buckets in seconds, fine enough to see the few milliseconds of an internal call.
LATENCY_BUCKETS = (0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5)

# Web page (XP-38). The browser opens short links on redirect-service and reads click counts from
# analytics-service, so the page needs their public addresses.
WEB_DIR = Path(__file__).parent / "web"
REDIRECT_PUBLIC_URL = os.environ.get("REDIRECT_PUBLIC_URL", "http://localhost:8000")
ANALYTICS_PUBLIC_URL = os.environ.get("ANALYTICS_PUBLIC_URL", "http://localhost:8003")


def origin(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def page_headers() -> dict[str, str]:
    """The page only loads its own script and style and only talks to LinkLite."""
    policy = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        f"connect-src 'self' {origin(ANALYTICS_PUBLIC_URL)}; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )
    return {
        "Content-Security-Policy": policy,
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }


def render_page() -> str:
    template = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    return template.replace(
        "{{REDIRECT_URL}}", html.escape(REDIRECT_PUBLIC_URL.rstrip("/"))
    ).replace("{{ANALYTICS_URL}}", html.escape(ANALYTICS_PUBLIC_URL.rstrip("/")))


class CreateLinkRequest(BaseModel):
    url: str


class LinkResponse(BaseModel):
    code: str
    url: str


def create_app(store: LinkStore | None = None) -> FastAPI:
    store = store or LinkStore(os.environ.get("LINK_DB_PATH", "links.db"))
    app = FastAPI(title="LinkLite link service")
    # Prometheus metrics at /metrics (request count and time per endpoint), see XP-45.
    # Registered before the routes so that /metrics is not taken by a catch-all route.
    metrics_registry = CollectorRegistry()
    Instrumentator(excluded_handlers=["^/metrics$", "^/health$"], registry=metrics_registry).add(
        metrics.default(latency_lowr_buckets=LATENCY_BUCKETS, registry=metrics_registry)
    ).instrument(app).expose(app, include_in_schema=False)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    page = render_page()
    # Only the script and the style; the page template is served by home() with its headers.
    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

    @app.get("/", include_in_schema=False)
    def home() -> HTMLResponse:
        return HTMLResponse(page, headers=page_headers())

    @app.post("/links", status_code=status.HTTP_201_CREATED)
    def create_link(request: CreateLinkRequest) -> LinkResponse:
        try:
            url = validate_url(request.url)
        except InvalidURLError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
            ) from exc
        link = store.create(url)
        return LinkResponse(code=link.code, url=link.url)

    @app.get("/links/{code}")
    def get_link(code: str) -> LinkResponse:
        link = store.get(code)
        if link is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Link not found")
        return LinkResponse(code=link.code, url=link.url)

    return app
