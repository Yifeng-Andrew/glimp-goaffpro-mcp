from __future__ import annotations

from datetime import datetime, timezone
import html
import json
import logging
import os
import time
from typing import Literal

import uvicorn
from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse

from mcp.server.auth.settings import (
    AuthSettings,
    ClientRegistrationOptions,
    RevocationOptions,
)
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

from glimp_goaffpro import core
from glimp_goaffpro.affiliate_admin import AffiliateAdmin
from remote_app.config import Settings, load_settings
from remote_app.oauth_provider import (
    READ_SCOPE,
    WRITE_SCOPE,
    GoAffProOAuthProvider,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("glimp-goaffpro-mcp")

Status = Literal["pending", "approved", "invited", "rejected"]

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)
WRITE_ANNOTATIONS = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)


def _clean_asset_urls(record: dict) -> None:
    """Ensure only validated HTTPS CDN asset URLs are returned to clients."""
    for name, asset in record["assets"].items():
        if asset:
            try:
                core.check_url(asset["url"])
            except (ValueError, TypeError):
                record["assets"][name] = None
    record["missing_assets"] = [k for k, v in record["assets"].items() if not v]
    record["website_ready_candidate"] = (
        record["status"] == "approved"
        and record["website_consent"] is True
        and not record["missing_assets"]
    )


def _render_login_html(
    request_id: str,
    client_name: str,
    redirect_uri: str,
    scopes: list[str],
    login_action: str = "/login",
    mode_label: str = "只读",
    error: str = "",
) -> str:
    err_html = f'<div class="error">{html.escape(error)}</div>' if error else ""
    scopes_html = ", ".join(html.escape(s) for s in scopes)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>授权访问 Glimp GoAffPro MCP</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0f172a; color: #e2e8f0; display: flex; align-items: center; justify-content: center; min-height: 100vh; margin: 0; padding: 16px; }}
    .card {{ background: #1e293b; border: 1px solid #334155; border-radius: 14px; padding: 28px; max-width: 420px; width: 100%; box-shadow: 0 12px 32px rgba(0,0,0,0.4); }}
    h1 {{ font-size: 20px; margin: 0 0 8px; color: #f8fafc; }}
    p {{ font-size: 14px; color: #94a3b8; line-height: 1.5; margin: 0 0 16px; }}
    .meta {{ background: #0f172a; border-radius: 8px; padding: 12px; font-size: 13px; margin-bottom: 18px; word-break: break-all; }}
    .meta div {{ margin: 4px 0; }}
    .label {{ color: #64748b; }}
    input[type=password] {{ width: 100%; box-sizing: border-box; padding: 11px 12px; border-radius: 8px; border: 1px solid #475569; background: #0f172a; color: #f8fafc; font-size: 15px; margin-bottom: 14px; }}
    .actions {{ display: flex; gap: 10px; }}
    button {{ flex: 1; padding: 11px; border: none; border-radius: 8px; font-size: 15px; font-weight: 600; cursor: pointer; }}
    .approve {{ background: #3b82f6; color: #fff; }}
    .approve:hover {{ background: #2563eb; }}
    .deny {{ background: #334155; color: #cbd5e1; }}
    .error {{ background: #7f1d1d; color: #fecaca; padding: 10px 12px; border-radius: 8px; font-size: 13px; margin-bottom: 14px; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>Glimp GoAffPro MCP 授权（{html.escape(mode_label)}）</h1>
    <p>以下 AI 客户端正在请求访问你的 GoAffPro 教练与联盟数据，请核对信息并输入管理员密码确认。</p>
    <div class="meta">
      <div><span class="label">客户端：</span>{html.escape(client_name)}</div>
      <div><span class="label">权限范围：</span>{scopes_html}</div>
      <div><span class="label">回调地址：</span>{html.escape(redirect_uri)}</div>
    </div>
    {err_html}
    <form method="post" action="{html.escape(login_action)}">
      <input type="hidden" name="request_id" value="{html.escape(request_id)}" />
      <input type="password" name="password" placeholder="输入管理员授权密码" autocomplete="current-password" autofocus />
      <div class="actions">
        <button type="submit" name="action" value="deny" class="deny">拒绝</button>
        <button type="submit" name="action" value="approve" class="approve">确认授权</button>
      </div>
    </form>
  </div>
</body>
</html>"""


def create_remote_mcp(
    settings: Settings | None = None,
    *,
    mock_transport=None,
) -> FastMCP:
    cfg = settings or load_settings()
    admin = AffiliateAdmin(
        mock_transport=mock_transport,
        allow_live_writes=cfg.enable_writes,
        write_allowlist=cfg.write_allowlist_ids,
    )
    upstream = (
        {}
        if mock_transport is None
        else {"token": "goaffpro-mock-token", "transport": mock_transport}
    )
    active_scopes = [READ_SCOPE, WRITE_SCOPE] if cfg.enable_writes else [READ_SCOPE]
    mode_label = (
        "读写·白名单受控"
        if cfg.enable_writes and cfg.write_allowlist_ids is not None
        else ("读写" if cfg.enable_writes else "只读")
    )

    oauth_provider = GoAffProOAuthProvider(
        db_path=cfg.data_dir / "oauth.db",
        public_base_url=cfg.public_base_url,
        admin_password=cfg.admin_password,
        static_bearer_token=cfg.static_bearer_token,
        access_token_ttl=cfg.access_token_ttl,
        refresh_token_ttl=cfg.refresh_token_ttl,
        default_scopes=active_scopes,
    )

    allowed_hosts = list(
        dict.fromkeys(
            [
                "127.0.0.1",
                "127.0.0.1:*",
                "localhost",
                "localhost:*",
                "192.168.178.179",
                "192.168.178.179:*",
                cfg.public_hostname,
                f"{cfg.public_hostname}:*",
                cfg.public_netloc,
            ]
        )
    )

    if cfg.enable_writes:
        scope_note = (
            f" Writes are currently restricted to allowlisted affiliate IDs: {sorted(cfg.write_allowlist_ids)}."
            if cfg.write_allowlist_ids is not None
            else " Writes are enabled for all affiliates."
        )
        server_instructions = (
            "Glimp GoAffPro MCP server (read-write mode). Exposes 10 read-only query tools and 4 write tools "
            "(assign_referral_coupon, remove_referral_coupon, change_coach_tag, set_coach_status)."
            f"{scope_note} "
            "All write tools support dry_run=True to preview changes before mutating GoAffPro and write non-PII audit logs. "
            "set_coach_status only transitions between pending and approved (approving may send a GoAffPro notification email). "
            "No local file downloads are performed; image URLs returned by get_coach_assets and get_coach_application "
            "are validated HTTPS CDN links that the user can download directly. "
            "Not all affiliates are coaches; verify eligibility and website_consent separately. "
            "For list_recently_approved_coaches, follow next_offset even if a page has zero matches."
        )
    else:
        server_instructions = (
            "Read-only Glimp GoAffPro MCP server. All 10 tools are strictly read-only. "
            "No local file downloads or upstream GoAffPro writes are performed; "
            "image URLs returned by get_coach_assets and get_coach_application are validated HTTPS CDN links "
            "that can be downloaded directly by the user. "
            "Not all affiliates are coaches; verify eligibility and website_consent separately. "
            "For list_recently_approved_coaches, follow next_offset even if a page has zero matches."
        )

    mcp = FastMCP(
        name="Glimp GoAffPro",
        instructions=server_instructions,
        auth_server_provider=oauth_provider,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(cfg.public_base_url),
            resource_server_url=AnyHttpUrl(cfg.mcp_url),
            client_registration_options=ClientRegistrationOptions(
                enabled=True,
                valid_scopes=list(active_scopes),
                default_scopes=list(active_scopes),
            ),
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=[READ_SCOPE],
        ),
        host=cfg.host,
        port=cfg.port,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts,
        ),
    )

    def _logged(tool_name: str, fn):
        t0 = time.perf_counter()
        try:
            res = fn()
            dt_ms = (time.perf_counter() - t0) * 1000
            logger.info("TOOL_OK %s %.1fms", tool_name, dt_ms)
            return res
        except Exception as exc:
            dt_ms = (time.perf_counter() - t0) * 1000
            logger.warning("TOOL_ERR %s %.1fms err=%s", tool_name, dt_ms, type(exc).__name__)
            raise

    def _page(**filters) -> dict:
        result = core.list_page(**filters, **upstream)
        for row in result["affiliates"]:
            _clean_asset_urls(row)
        return result

    # --- Custom HTTP routes: health check & OAuth consent login page ---

    def _audit_write(
        tool_name: str,
        affiliate_id: int,
        dry_run: bool,
        outcome: str,
        detail: dict | None = None,
    ) -> None:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "tool": tool_name,
            "affiliate_id": affiliate_id,
            "dry_run": dry_run,
            "outcome": outcome,
        }
        if detail:
            entry["detail"] = detail
        line = json.dumps(entry, ensure_ascii=False)
        logger.info("WRITE_AUDIT %s", line)
        try:
            audit_path = cfg.data_dir / "write_audit.jsonl"
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            logger.warning("Failed to append write audit log")

    def _run_write(tool_name: str, affiliate_id: int, dry_run: bool, fn):
        t0 = time.perf_counter()
        try:
            res = fn()
            dt_ms = (time.perf_counter() - t0) * 1000
            _audit_write(
                tool_name,
                affiliate_id,
                dry_run,
                "ok",
                {"changed": res.get("changed"), "ms": round(dt_ms, 1)},
            )
            return res
        except Exception as exc:
            dt_ms = (time.perf_counter() - t0) * 1000
            _audit_write(
                tool_name,
                affiliate_id,
                dry_run,
                "error",
                {"error_type": type(exc).__name__, "ms": round(dt_ms, 1)},
            )
            raise

    @mcp.custom_route("/health", methods=["GET"])
    async def health_check(_request: Request) -> JSONResponse:
        key_ok = bool(os.environ.get("GOAFFPRO_API_KEY", "").strip())
        return JSONResponse(
            {
                "status": "ok",
                "mode": "read_write" if cfg.enable_writes else "read_only",
                "tools_count": 14 if cfg.enable_writes else 10,
                "enable_writes": cfg.enable_writes,
                "write_allowlist_active": cfg.write_allowlist_ids is not None,
                "api_key_configured": key_ok,
            },
            status_code=200,
        )

    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def oauth_login(request: Request) -> HTMLResponse | RedirectResponse:
        client_ip = (
            request.headers.get(
                "x-forwarded-for", request.client.host if request.client else "unknown"
            )
            .split(",")[0]
            .strip()
        )

        login_action = f"{cfg.public_base_path}/login"
        if request.method == "GET":
            request_id = request.query_params.get("request_id", "")
            pending = oauth_provider.get_pending_auth(request_id)
            if not pending:
                return HTMLResponse(
                    "<h3>授权请求已过期或无效，请返回客户端重新发起连接。</h3>",
                    status_code=400,
                )
            client_name = pending["client"].client_name or pending["client_id"]
            return HTMLResponse(
                _render_login_html(
                    request_id=request_id,
                    client_name=client_name,
                    redirect_uri=pending["params"]["redirect_uri"],
                    scopes=pending["params"]["scopes"],
                    login_action=login_action,
                    mode_label=mode_label,
                )
            )

        form = await request.form()
        request_id = str(form.get("request_id", ""))
        action = str(form.get("action", "approve"))
        password = str(form.get("password", ""))

        pending = oauth_provider.get_pending_auth(request_id)
        if not pending:
            return HTMLResponse(
                "<h3>授权请求已过期或无效，请返回客户端重新发起连接。</h3>",
                status_code=400,
            )

        if action == "deny":
            redirect_url = oauth_provider.complete_authorization(
                request_id, approve=False
            )
            return RedirectResponse(url=redirect_url or "/", status_code=302)

        if oauth_provider.rate_limiter.is_blocked(client_ip):
            client_name = pending["client"].client_name or pending["client_id"]
            return HTMLResponse(
                _render_login_html(
                    request_id=request_id,
                    client_name=client_name,
                    redirect_uri=pending["params"]["redirect_uri"],
                    scopes=pending["params"]["scopes"],
                    login_action=login_action,
                    mode_label=mode_label,
                    error="密码错误次数过多，请 10 分钟后再试。",
                ),
                status_code=429,
            )

        if not oauth_provider.verify_password(password):
            oauth_provider.rate_limiter.record_failure(client_ip)
            client_name = pending["client"].client_name or pending["client_id"]
            return HTMLResponse(
                _render_login_html(
                    request_id=request_id,
                    client_name=client_name,
                    redirect_uri=pending["params"]["redirect_uri"],
                    scopes=pending["params"]["scopes"],
                    login_action=login_action,
                    mode_label=mode_label,
                    error="管理员密码错误，请重试。",
                ),
                status_code=401,
            )

        oauth_provider.rate_limiter.reset(client_ip)
        redirect_url = oauth_provider.complete_authorization(request_id, approve=True)
        return RedirectResponse(url=redirect_url or "/", status_code=302)

    # --- 10 Read-Only MCP Tools (no local download, no upstream writes) ---

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_affiliates(
        status: Status | None = None,
        created_at_min: str | None = None,
        updated_at_min: str | None = None,
        group_id: int | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """List affiliate applicants one page at a time; follow next_offset. Dates require timezone. Group filter is local to each page; not all affiliates are coaches."""
        return _logged(
            "list_affiliates",
            lambda: _page(
                status=status,
                created_at_min=created_at_min,
                updated_at_min=updated_at_min,
                group_id=group_id,
                limit=limit,
                offset=offset,
            ),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_new_coaches(
        created_at_min: str,
        created_at_max: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """List new applications in a time window; verify coach eligibility separately. Follow next_offset."""
        return _logged(
            "list_new_coaches",
            lambda: _page(
                created_at_min=created_at_min,
                created_at_max=created_at_max,
                limit=limit,
                offset=offset,
            ),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_pending_coaches(limit: int = 50, offset: int = 0) -> dict:
        """List pending affiliate applications, without approving anyone."""
        return _logged(
            "list_pending_coaches",
            lambda: _page(status="pending", limit=limit, offset=offset),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_approved_coaches(limit: int = 50, offset: int = 0) -> dict:
        """List approved affiliates; approval alone does not establish website consent."""
        return _logged(
            "list_approved_coaches",
            lambda: _page(status="approved", limit=limit, offset=offset),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_updated_coaches(
        updated_at_min: str,
        updated_at_max: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """List updated affiliates in a time window."""
        return _logged(
            "list_updated_coaches",
            lambda: _page(
                updated_at_min=updated_at_min,
                updated_at_max=updated_at_max,
                limit=limit,
                offset=offset,
            ),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_coach_application(affiliate_id: int) -> dict:
        """Get one complete application, including Glimp form fields, consent, approved_at, and validated original image URLs/metadata."""
        def _do():
            record = core.get_application(affiliate_id, **upstream)
            _clean_asset_urls(record)
            return record

        return _logged("get_coach_application", _do)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_coach_assets(affiliate_id: int) -> dict:
        """Return validated original profile photo and company logo CDN URLs and metadata so the user can download them directly."""
        def _do():
            record = core.get_application(affiliate_id, **upstream)
            _clean_asset_urls(record)
            return {
                "affiliate_id": affiliate_id,
                "assets": record["assets"],
                "missing_assets": record["missing_assets"],
            }

        return _logged("get_coach_assets", _do)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_recently_approved_coaches(
        approved_at_min: str,
        approved_at_max: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """List currently approved affiliates by actual approved_at. Filtering is local to each page. Follow next_offset even if no rows match. Unknown approval dates are excluded. Verify coach eligibility separately."""
        def _do():
            data = _page(
                status="approved",
                approved_at_min=approved_at_min,
                approved_at_max=approved_at_max,
                limit=limit,
                offset=offset,
            )
            matches = [
                {key: row[key] for key in ("id", "name", "status", "approved_at")}
                for row in data["affiliates"]
            ]
            return {
                "affiliates": matches,
                "scanned_count": data["page_count"],
                "matched_count": len(matches),
                "next_offset": data["next_offset"],
            }

        return _logged("list_recently_approved_coaches", _do)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_coach_referral_coupons(
        affiliate_id: int, limit: int = 50, offset: int = 0
    ) -> dict:
        """List referral coupons assigned to one affiliate. Follow next_offset to fetch more."""
        return _logged(
            "list_coach_referral_coupons",
            lambda: admin.list_referral_coupons(
                affiliate_id, limit=limit, offset=offset
            ),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def get_coach_tags(affiliate_id: int) -> dict:
        """Read the GoAffPro tags assigned to one affiliate."""
        return _logged("get_coach_tags", lambda: admin.get_tags(affiliate_id))

    if cfg.enable_writes:
        @mcp.tool(annotations=WRITE_ANNOTATIONS)
        def assign_referral_coupon(
            affiliate_id: int,
            code: str,
            discount_type: Literal["percentage", "fixed_amount", "free_shipping"],
            discount_value: float,
            dry_run: bool = False,
        ) -> dict:
            """Assign an existing store referral coupon to one affiliate. Subject to WRITE_ALLOWLIST_IDS when configured. Set dry_run=True to preview without writing."""
            def _do():
                if dry_run:
                    admin._require_write_allowed(affiliate_id)
                    existing = admin.list_referral_coupons(affiliate_id, code=code)["coupons"]
                    return {
                        "affiliate_id": affiliate_id,
                        "code": code.strip(),
                        "dry_run": True,
                        "existing": existing,
                        "would_change": not bool(existing),
                        "changed": False,
                    }
                return admin.assign_referral_coupon(
                    affiliate_id, code, discount_type, discount_value
                )

            return _run_write("assign_referral_coupon", affiliate_id, dry_run, _do)

        @mcp.tool(annotations=WRITE_ANNOTATIONS)
        def remove_referral_coupon(
            affiliate_id: int, code: str, dry_run: bool = False
        ) -> dict:
            """Remove one referral coupon assignment from an affiliate. Subject to WRITE_ALLOWLIST_IDS when configured. Set dry_run=True to preview without writing."""
            def _do():
                if dry_run:
                    admin._require_write_allowed(affiliate_id)
                    existing = admin.list_referral_coupons(affiliate_id, code=code)["coupons"]
                    return {
                        "affiliate_id": affiliate_id,
                        "code": code.strip(),
                        "dry_run": True,
                        "existing": existing,
                        "would_change": bool(existing),
                        "changed": False,
                    }
                return admin.remove_referral_coupon(affiliate_id, code)

            return _run_write("remove_referral_coupon", affiliate_id, dry_run, _do)

        @mcp.tool(annotations=WRITE_ANNOTATIONS)
        def change_coach_tag(
            affiliate_id: int,
            tag: str,
            action: Literal["add", "remove"],
            dry_run: bool = False,
        ) -> dict:
            """Add or remove one tag on an affiliate while retaining all other tags. Subject to WRITE_ALLOWLIST_IDS when configured. Set dry_run=True to preview without writing."""
            def _do():
                if dry_run:
                    admin._require_write_allowed(affiliate_id)
                    tags = admin.get_tags(affiliate_id)["tags"]
                    clean_tag = tag.strip()
                    would_change = (action == "add" and clean_tag not in tags) or (
                        action == "remove" and clean_tag in tags
                    )
                    desired = (
                        [*tags, clean_tag]
                        if (action == "add" and clean_tag not in tags)
                        else (
                            [t for t in tags if t != clean_tag]
                            if action == "remove"
                            else tags
                        )
                    )
                    return {
                        "affiliate_id": affiliate_id,
                        "dry_run": True,
                        "current_tags": tags,
                        "desired_tags": desired,
                        "would_change": would_change,
                        "changed": False,
                    }
                return admin.change_tag(affiliate_id, tag, action)

            return _run_write("change_coach_tag", affiliate_id, dry_run, _do)

        @mcp.tool(annotations=WRITE_ANNOTATIONS)
        def set_coach_status(
            affiliate_id: int,
            status: Literal["pending", "approved"],
            dry_run: bool = False,
        ) -> dict:
            """Transition one affiliate between pending and approved (approving may send GoAffPro notification email). Subject to WRITE_ALLOWLIST_IDS when configured. Set dry_run=True to preview without writing."""
            def _do():
                if dry_run:
                    admin._require_write_allowed(affiliate_id)
                    previous = admin._status(affiliate_id)
                    return {
                        "affiliate_id": affiliate_id,
                        "dry_run": True,
                        "previous_status": previous,
                        "target_status": status,
                        "supported_transition": previous in {"pending", "approved"},
                        "would_change": previous in {"pending", "approved"}
                        and previous != status,
                        "changed": False,
                    }
                return admin.set_status(affiliate_id, status)

            return _run_write("set_coach_status", affiliate_id, dry_run, _do)

    return mcp


def main() -> None:
    cfg = load_settings()
    mcp = create_remote_mcp(cfg)
    app = mcp.streamable_http_app()
    uvicorn.run(
        app,
        host=cfg.host,
        port=cfg.port,
        proxy_headers=True,
        forwarded_allow_ips="*",
        log_level="info",
    )


if __name__ == "__main__":
    main()
