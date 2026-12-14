import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "sqlite:///./infra_drift.db"
    )
    # When set, write endpoints require header X-API-Key with this value.
    # Unset means open writes, intended only for local development.
    admin_api_key: str | None = os.getenv("ADMIN_API_KEY") or None


settings = Settings()
