from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass(frozen=True)
class Settings:
    public_base_url: str
    data_dir: Path
    admin_password: str
    static_bearer_token: str
    host: str
    port: int
    access_token_ttl: int
    refresh_token_ttl: int
    enable_writes: bool = False
    write_allowlist_ids: frozenset[int] | None = None

    @property
    def mcp_url(self) -> str:
        return f"{self.public_base_url.rstrip('/')}/mcp"

    @property
    def public_netloc(self) -> str:
        parsed = urlparse(self.public_base_url)
        return parsed.netloc or parsed.path

    @property
    def public_hostname(self) -> str:
        parsed = urlparse(self.public_base_url)
        return parsed.hostname or parsed.netloc or parsed.path


    @property
    def public_base_path(self) -> str:
        parsed = urlparse(self.public_base_url)
        return parsed.path.rstrip("/")


def load_settings() -> Settings:
    public_base_url = os.environ.get(
        "PUBLIC_BASE_URL", "https://inas.tail9c24f7.ts.net/goaffpro"
    ).rstrip("/")
    admin_password = os.environ.get("ADMIN_PASSWORD", "").strip()
    static_bearer_token = os.environ.get("STATIC_BEARER_TOKEN", "").strip()

    if not admin_password:
        raise RuntimeError("ADMIN_PASSWORD environment variable must be set")
    if not static_bearer_token:
        raise RuntimeError("STATIC_BEARER_TOKEN environment variable must be set")

    enable_writes = os.environ.get("ENABLE_WRITES", "false").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    raw_allowlist = os.environ.get("WRITE_ALLOWLIST_IDS", "").strip()
    write_allowlist_ids: frozenset[int] | None = None
    if raw_allowlist:
        write_allowlist_ids = frozenset(
            int(part.strip()) for part in raw_allowlist.split(",") if part.strip()
        )

    return Settings(
        public_base_url=public_base_url,
        data_dir=Path(os.environ.get("DATA_DIR", "/app/data")),
        admin_password=admin_password,
        static_bearer_token=static_bearer_token,
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8766")),
        access_token_ttl=int(
            os.environ.get("ACCESS_TOKEN_TTL_SECONDS", str(30 * 24 * 3600))
        ),
        refresh_token_ttl=int(
            os.environ.get("REFRESH_TOKEN_TTL_SECONDS", str(180 * 24 * 3600))
        ),
        enable_writes=enable_writes,
        write_allowlist_ids=write_allowlist_ids,
    )
