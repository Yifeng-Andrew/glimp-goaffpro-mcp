"""Tests for the remote OAuth 2.1 + Streamable HTTP wrapper."""
import asyncio
import json
from pathlib import Path

import httpx
from starlette.testclient import TestClient

from remote_app.config import Settings
from remote_app.server import create_remote_mcp

EXPECTED_TOOLS = {
    "list_affiliates",
    "list_new_coaches",
    "list_pending_coaches",
    "list_approved_coaches",
    "list_updated_coaches",
    "get_coach_application",
    "get_coach_assets",
    "list_recently_approved_coaches",
    "list_coach_referral_coupons",
    "get_coach_tags",
}


def _make_settings(tmp_path: Path) -> Settings:
    return Settings(
        public_base_url="https://inas.tail9c24f7.ts.net/goaffpro",
        data_dir=tmp_path / "data",
        admin_password="test-admin-password",
        static_bearer_token="test-static-token",
        host="127.0.0.1",
        port=8766,
        access_token_ttl=3600,
        refresh_token_ttl=7200,
    )


def _mock_transport() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/admin/affiliates":
            return httpx.Response(
                200,
                json={
                    "affiliates": [
                        {
                            "id": 101,
                            "name": "Test Coach",
                            "email": "coach@example.com",
                            "status": "approved",
                            "created_at": "2026-12-01T10:00:00Z",
                            "updated_at": "2026-12-02T10:00:00Z",
                            "approved_at": "2026-12-02T09:00:00Z",
                            "avatar": {
                                "url": "https://creatives.goaffpro.com/avatar.jpg",
                                "size": 12345,
                                "type": "image/jpeg",
                            },
                            "signup_data": {
                                "company_logo": {
                                    "url": "https://evil.example.com/bad.jpg"
                                },
                                "website_consent": "Yes",
                            },
                        }
                    ],
                    "total_results": 1,
                },
            )
        if request.url.path == "/v1/admin/affiliates/101/tags":
            return httpx.Response(200, json={"tags": ["coach", "nl"]})
        if request.url.path == "/v1/admin/coupons":
            return httpx.Response(
                200,
                json={
                    "coupons": [
                        {
                            "affiliate_id": 101,
                            "type": "referral",
                            "code": "COACH10",
                            "discount_type": "percentage",
                            "discount_value": 10,
                        }
                    ]
                },
            )
        return httpx.Response(404, json={"error": "not found"})

    return httpx.MockTransport(handler)


def test_remote_exposes_exact_ten_read_only_tools(tmp_path):
    mcp = create_remote_mcp(_make_settings(tmp_path), mock_transport=_mock_transport())
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS
    assert "download_coach_assets" not in names
    assert all(t.annotations and t.annotations.readOnlyHint is True for t in tools)


def test_remote_http_health_oauth_and_bearer_auth(tmp_path):
    mcp = create_remote_mcp(_make_settings(tmp_path), mock_transport=_mock_transport())
    app = mcp.streamable_http_app()
    with TestClient(app, base_url="http://127.0.0.1:8766") as client:
        # 1. Health check is public
        health = client.get("/health")
        assert health.status_code == 200
        body = health.json()
        assert body["status"] == "ok"
        assert body["tools_count"] == 10
        assert body["mode"] == "read_only"

        # 2. OAuth metadata discovery works
        meta = client.get("/.well-known/oauth-authorization-server")
        assert meta.status_code == 200
        assert meta.json()["issuer"].rstrip("/") == "https://inas.tail9c24f7.ts.net/goaffpro"
        assert meta.json()["authorization_endpoint"] == "https://inas.tail9c24f7.ts.net/goaffpro/authorize"
        assert meta.json()["token_endpoint"] == "https://inas.tail9c24f7.ts.net/goaffpro/token"

        # 3. Unauthenticated /mcp is rejected with 401
        unauth = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
            headers={"Accept": "application/json, text/event-stream"},
        )
        assert unauth.status_code == 401

        # 4. Authenticated /mcp with static Bearer token works & returns 10 tools
        auth_headers = {
            "Authorization": "Bearer test-static-token",
            "Accept": "application/json, text/event-stream",
        }
        listed = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers=auth_headers,
        )
        assert listed.status_code == 200
        tool_names = {t["name"] for t in listed.json()["result"]["tools"]}
        assert tool_names == EXPECTED_TOOLS

        # 5. get_coach_assets strips non-CDN URLs and preserves valid CDN URL
        assets_resp = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "get_coach_assets", "arguments": {"affiliate_id": 101}},
            },
            headers=auth_headers,
        )
        assert assets_resp.status_code == 200
        result_text = assets_resp.json()["result"]["content"][0]["text"]
        assets_data = json.loads(result_text)
        assert assets_data["assets"]["profile_photo"]["url"] == "https://creatives.goaffpro.com/avatar.jpg"
        assert assets_data["assets"]["company_logo"] is None


def test_remote_write_mode_tools_allowlist_and_audit(tmp_path, monkeypatch):
    import pytest
    from glimp_goaffpro.affiliate_admin import AffiliateAdmin

    # 1. Non-allowlisted ID is blocked BEFORE retrieving credentials
    monkeypatch.setattr(
        "glimp_goaffpro.affiliate_admin.api_key",
        lambda: pytest.fail("Non-allowlisted write must not retrieve credentials"),
    )
    gated_admin = AffiliateAdmin(allow_live_writes=True, write_allowlist={12709965})
    with pytest.raises(PermissionError, match="WRITE_ALLOWLIST_IDS"):
        gated_admin.change_tag(999999, "test", "add")

    # 2. Remote MCP with enable_writes=True exposes 14 tools (10 read + 4 write)
    cfg = Settings(
        public_base_url="https://inas.tail9c24f7.ts.net/goaffpro",
        data_dir=tmp_path / "data",
        admin_password="test-admin-password",
        static_bearer_token="test-static-token",
        host="127.0.0.1",
        port=8766,
        access_token_ttl=3600,
        refresh_token_ttl=7200,
        enable_writes=True,
        write_allowlist_ids=frozenset({101}),
    )
    mcp = create_remote_mcp(cfg, mock_transport=_mock_transport())
    assert "read-write mode" in (mcp.instructions or "")
    assert "4 write tools" in (mcp.instructions or "")
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    assert names == EXPECTED_TOOLS | {
        "assign_referral_coupon",
        "remove_referral_coupon",
        "change_coach_tag",
        "set_coach_status",
    }
    assert "download_coach_assets" not in names

    # 3. Health reports read_write and dry_run writes audit log
    with TestClient(mcp.streamable_http_app(), base_url="http://127.0.0.1:8766") as client:
        h = client.get("/health").json()
        assert h["mode"] == "read_write"
        assert h["tools_count"] == 14
        assert h["write_allowlist_active"] is True

        auth_headers = {
            "Authorization": "Bearer test-static-token",
            "Accept": "application/json, text/event-stream",
        }
        res = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {
                    "name": "change_coach_tag",
                    "arguments": {
                        "affiliate_id": 101,
                        "tag": "mcp-test",
                        "action": "add",
                        "dry_run": True,
                    },
                },
            },
            headers=auth_headers,
        )
        assert res.status_code == 200
        payload = json.loads(res.json()["result"]["content"][0]["text"])
        assert payload["dry_run"] is True
        assert payload["would_change"] is True
        assert "mcp-test" in payload["desired_tags"]

    audit_file = cfg.data_dir / "write_audit.jsonl"
    assert audit_file.exists()
    entries = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["tool"] == "change_coach_tag"
    assert entries[0]["affiliate_id"] == 101
    assert entries[0]["dry_run"] is True
    assert entries[0]["outcome"] == "ok"

