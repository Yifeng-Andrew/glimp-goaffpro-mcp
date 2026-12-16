from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from pydantic import AnyUrl

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

READ_SCOPE = "goaffpro:read"
WRITE_SCOPE = "goaffpro:write"
DEFAULT_SCOPES = [READ_SCOPE]


class RateLimiter:
    """Simple per-IP failed login rate limiter."""

    def __init__(self, max_failures: int = 5, window_seconds: int = 600) -> None:
        self.max_failures = max_failures
        self.window_seconds = window_seconds
        self._failures: dict[str, list[float]] = defaultdict(list)

    def _prune(self, key: str) -> None:
        cutoff = time.time() - self.window_seconds
        self._failures[key] = [t for t in self._failures[key] if t > cutoff]

    def is_blocked(self, key: str) -> bool:
        self._prune(key)
        return len(self._failures[key]) >= self.max_failures

    def record_failure(self, key: str) -> None:
        self._prune(key)
        self._failures[key].append(time.time())

    def reset(self, key: str) -> None:
        self._failures.pop(key, None)


class GoAffProOAuthProvider(
    OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]
):
    """SQLite-persisted OAuth 2.1 + PKCE + DCR provider with static Bearer fallback."""

    def __init__(
        self,
        db_path: Path,
        public_base_url: str,
        admin_password: str,
        static_bearer_token: str,
        access_token_ttl: int = 30 * 24 * 3600,
        refresh_token_ttl: int = 180 * 24 * 3600,
        default_scopes: list[str] | None = None,
    ) -> None:
        self.db_path = db_path
        self.public_base_url = public_base_url.rstrip("/")
        self.resource_server_url = f"{self.public_base_url}/mcp"
        self.admin_password = admin_password
        self.static_bearer_token = static_bearer_token
        self.access_token_ttl = access_token_ttl
        self.refresh_token_ttl = refresh_token_ttl
        self.default_scopes = list(default_scopes or DEFAULT_SCOPES)
        self.rate_limiter = RateLimiter(max_failures=5, window_seconds=600)

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        try:
            self.db_path.chmod(0o600)
        except OSError:
            pass

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clients (
                    client_id TEXT PRIMARY KEY,
                    client_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pending_auth (
                    request_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_codes (
                    code TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    code_challenge TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL,
                    redirect_uri_provided_explicitly INTEGER NOT NULL,
                    scopes_json TEXT NOT NULL,
                    resource TEXT,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS access_tokens (
                    token TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    resource TEXT,
                    expires_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS refresh_tokens (
                    token TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                );
                """
            )

    def _cleanup_expired(self) -> None:
        now = time.time()
        with self._conn() as conn:
            conn.execute("DELETE FROM pending_auth WHERE expires_at < ?", (now,))
            conn.execute("DELETE FROM auth_codes WHERE expires_at < ?", (now,))
            conn.execute("DELETE FROM access_tokens WHERE expires_at < ?", (int(now),))
            conn.execute("DELETE FROM refresh_tokens WHERE expires_at < ?", (int(now),))

    # --- Client registration & lookup ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT client_json FROM clients WHERE client_id = ?", (client_id,)
            ).fetchone()
        if not row:
            return None
        return OAuthClientInformationFull.model_validate_json(row["client_json"])

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            client_info.client_id = f"mcp_{secrets.token_urlsafe(16)}"
        with self._conn() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO clients (client_id, client_json, created_at) VALUES (?, ?, ?)",
                (client_info.client_id, client_info.model_dump_json(), time.time()),
            )

    # --- Interactive authorization ---

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        self._cleanup_expired()
        request_id = secrets.token_urlsafe(24)
        payload = {
            "state": params.state,
            "scopes": list(params.scopes or self.default_scopes),
            "code_challenge": params.code_challenge,
            "redirect_uri": str(params.redirect_uri),
            "redirect_uri_provided_explicitly": bool(
                params.redirect_uri_provided_explicitly
            ),
            "resource": params.resource,
        }
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO pending_auth (request_id, client_id, params_json, expires_at) VALUES (?, ?, ?, ?)",
                (request_id, client.client_id, json.dumps(payload), time.time() + 600),
            )
        return f"{self.public_base_url}/login?request_id={request_id}"

    def get_pending_auth(self, request_id: str) -> dict[str, Any] | None:
        self._cleanup_expired()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT p.client_id, p.params_json, p.expires_at, c.client_json "
                "FROM pending_auth p JOIN clients c ON p.client_id = c.client_id "
                "WHERE p.request_id = ?",
                (request_id,),
            ).fetchone()
        if not row or row["expires_at"] < time.time():
            return None
        return {
            "request_id": request_id,
            "client_id": row["client_id"],
            "client": OAuthClientInformationFull.model_validate_json(row["client_json"]),
            "params": json.loads(row["params_json"]),
        }

    def verify_password(self, password: str) -> bool:
        return hmac.compare_digest(
            password.encode("utf-8"), self.admin_password.encode("utf-8")
        )

    def complete_authorization(self, request_id: str, approve: bool) -> str | None:
        pending = self.get_pending_auth(request_id)
        if not pending:
            return None

        with self._conn() as conn:
            conn.execute("DELETE FROM pending_auth WHERE request_id = ?", (request_id,))

        params = pending["params"]
        redirect_uri = params["redirect_uri"]
        state = params.get("state")

        if not approve:
            return construct_redirect_uri(
                redirect_uri, error="access_denied", state=state
            )

        code = secrets.token_urlsafe(32)
        expires_at = time.time() + 300
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO auth_codes "
                "(code, client_id, code_challenge, redirect_uri, redirect_uri_provided_explicitly, scopes_json, resource, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    code,
                    pending["client_id"],
                    params["code_challenge"],
                    redirect_uri,
                    1 if params["redirect_uri_provided_explicitly"] else 0,
                    json.dumps(params["scopes"]),
                    params.get("resource"),
                    expires_at,
                ),
            )
        return construct_redirect_uri(redirect_uri, code=code, state=state)

    # --- Authorization code exchange ---

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM auth_codes WHERE code = ? AND client_id = ?",
                (authorization_code, client.client_id),
            ).fetchone()
        if not row or row["expires_at"] < time.time():
            return None
        return AuthorizationCode(
            code=row["code"],
            client_id=row["client_id"],
            code_challenge=row["code_challenge"],
            redirect_uri=AnyUrl(row["redirect_uri"]),
            redirect_uri_provided_explicitly=bool(
                row["redirect_uri_provided_explicitly"]
            ),
            scopes=json.loads(row["scopes_json"]),
            resource=row["resource"],
            expires_at=row["expires_at"],
        )

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        with self._conn() as conn:
            conn.execute(
                "DELETE FROM auth_codes WHERE code = ?", (authorization_code.code,)
            )

        access_token_str = f"gap_at_{secrets.token_urlsafe(32)}"
        refresh_token_str = f"gap_rt_{secrets.token_urlsafe(32)}"
        now = int(time.time())
        access_exp = now + self.access_token_ttl
        refresh_exp = now + self.refresh_token_ttl
        scopes = list(authorization_code.scopes or self.default_scopes)
        resource = authorization_code.resource or self.resource_server_url

        with self._conn() as conn:
            conn.execute(
                "INSERT INTO access_tokens (token, client_id, scopes_json, resource, expires_at) VALUES (?, ?, ?, ?, ?)",
                (
                    access_token_str,
                    client.client_id,
                    json.dumps(scopes),
                    resource,
                    access_exp,
                ),
            )
            conn.execute(
                "INSERT INTO refresh_tokens (token, client_id, scopes_json, expires_at) VALUES (?, ?, ?, ?)",
                (refresh_token_str, client.client_id, json.dumps(scopes), refresh_exp),
            )

        return OAuthToken(
            access_token=access_token_str,
            token_type="Bearer",
            expires_in=self.access_token_ttl,
            scope=" ".join(scopes),
            refresh_token=refresh_token_str,
        )

    # --- Refresh token ---

    async def load_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: str
    ) -> RefreshToken | None:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM refresh_tokens WHERE token = ? AND client_id = ?",
                (refresh_token, client.client_id),
            ).fetchone()
        if not row or row["expires_at"] < int(time.time()):
            return None
        return RefreshToken(
            token=row["token"],
            client_id=row["client_id"],
            scopes=json.loads(row["scopes_json"]),
            expires_at=row["expires_at"],
        )

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:
        new_scopes = scopes or refresh_token.scopes or self.default_scopes
        new_access = f"gap_at_{secrets.token_urlsafe(32)}"
        new_refresh = f"gap_rt_{secrets.token_urlsafe(32)}"
        now = int(time.time())
        access_exp = now + self.access_token_ttl
        refresh_exp = now + self.refresh_token_ttl

        with self._conn() as conn:
            conn.execute(
                "DELETE FROM refresh_tokens WHERE token = ?", (refresh_token.token,)
            )
            conn.execute(
                "INSERT INTO access_tokens (token, client_id, scopes_json, resource, expires_at) VALUES (?, ?, ?, ?, ?)",
                (
                    new_access,
                    client.client_id,
                    json.dumps(new_scopes),
                    self.resource_server_url,
                    access_exp,
                ),
            )
            conn.execute(
                "INSERT INTO refresh_tokens (token, client_id, scopes_json, expires_at) VALUES (?, ?, ?, ?)",
                (new_refresh, client.client_id, json.dumps(new_scopes), refresh_exp),
            )

        return OAuthToken(
            access_token=new_access,
            token_type="Bearer",
            expires_in=self.access_token_ttl,
            scope=" ".join(new_scopes),
            refresh_token=new_refresh,
        )

    # --- Access token verification (OAuth + Static Bearer Token) ---

    async def load_access_token(self, token: str) -> AccessToken | None:
        if token and hmac.compare_digest(
            token.encode("utf-8"), self.static_bearer_token.encode("utf-8")
        ):
            return AccessToken(
                token=token,
                client_id="static-bearer-client",
                scopes=list(self.default_scopes),
                expires_at=None,
                resource=self.resource_server_url,
                subject="owner",
            )

        with self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM access_tokens WHERE token = ?", (token,)
            ).fetchone()
        if not row:
            return None
        if row["expires_at"] and row["expires_at"] < int(time.time()):
            return None
        return AccessToken(
            token=row["token"],
            client_id=row["client_id"],
            scopes=json.loads(row["scopes_json"]),
            expires_at=row["expires_at"],
            resource=row["resource"],
            subject="owner",
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        with self._conn() as conn:
            if isinstance(token, AccessToken):
                conn.execute(
                    "DELETE FROM access_tokens WHERE token = ?", (token.token,)
                )
            elif isinstance(token, RefreshToken):
                conn.execute(
                    "DELETE FROM refresh_tokens WHERE token = ?", (token.token,)
                )
