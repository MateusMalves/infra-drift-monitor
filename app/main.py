from fastapi import FastAPI

from app.api import router

app = FastAPI(
    title="Infra Drift Monitor",
    description=(
        "Desired-vs-observed configuration drift detection for "
        "infrastructure resources: idempotent snapshot ingestion, "
        "path-level diff with ignore/critical rules, and a drift "
        "event lifecycle (open, acknowledged, auto-resolved)."
    ),
    version="0.1.0",
)
app.include_router(router)
