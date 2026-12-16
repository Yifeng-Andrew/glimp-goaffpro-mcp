"""GoAffPro MCP tools. The local server remains loopback-only."""
import os
from typing import Literal
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from . import core
from .affiliate_admin import AffiliateAdmin

Status = Literal['pending', 'approved', 'invited', 'rejected']

def create_server(*, remote=False, mock_transport=None, **kwargs):
    if remote and mock_transport is not None:
        raise ValueError('Affiliate write simulation is local only')
    admin = AffiliateAdmin(mock_transport=mock_transport)
    mcp = FastMCP('Glimp GoAffPro', host='127.0.0.1', port=8765,
                  stateless_http=True, json_response=True, log_level='WARNING',
                  **kwargs)
    read = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                           idempotentHint=True, openWorldHint=True)
    upstream = {} if mock_transport is None else {'token': 'goaffpro-mock-token', 'transport': mock_transport}

    def page(**filters):
        result = core.list_page(**filters, **upstream)
        if remote:
            # Reduce bulk disclosure; detailed records remain available individually.
            for row in result['affiliates']:
                for key in ('signup_data','kvk','vat','phone','acquisition_source','monthly_new_clients','approved_at'):
                    row.pop(key, None)
                clean_asset_urls(row)
        return result

    def clean_asset_urls(a):
        for name, asset in a['assets'].items():
            if asset:
                try:
                    core.check_url(asset['url'])
                except (ValueError, TypeError):
                    a['assets'][name] = None
        a['missing_assets'] = [k for k,v in a['assets'].items() if not v]
        a['website_ready_candidate'] = (a['status']=='approved' and
            a['website_consent'] is True and not a['missing_assets'])

    @mcp.tool(annotations=read)
    def list_affiliates(status: Status | None = None, created_at_min: str | None = None,
                        updated_at_min: str | None = None, group_id: int | None = None,
                        limit: int = 50, offset: int = 0) -> dict:
        """List affiliate applicants one page at a time; follow next_offset. Dates require timezone. Group filter is local to each page; not all affiliates are coaches."""
        return page(status=status, created_at_min=created_at_min, updated_at_min=updated_at_min,
                    group_id=group_id, limit=limit, offset=offset)

    @mcp.tool(annotations=read)
    def list_new_coaches(created_at_min: str, created_at_max: str | None = None,
                         limit: int = 50, offset: int = 0) -> dict:
        """List new applications in a time window; verify coach eligibility separately. Follow next_offset."""
        return page(created_at_min=created_at_min, created_at_max=created_at_max, limit=limit, offset=offset)

    @mcp.tool(annotations=read)
    def list_pending_coaches(limit: int = 50, offset: int = 0) -> dict:
        """List pending affiliate applications, without approving anyone."""
        return page(status='pending', limit=limit, offset=offset)

    @mcp.tool(annotations=read)
    def list_approved_coaches(limit: int = 50, offset: int = 0) -> dict:
        """List approved affiliates; approval alone does not establish website consent."""
        return page(status='approved', limit=limit, offset=offset)

    @mcp.tool(annotations=read)
    def list_updated_coaches(updated_at_min: str, updated_at_max: str | None = None,
                             limit: int = 50, offset: int = 0) -> dict:
        """List updated affiliates. Updated-time filter still requires Glimp live validation."""
        return page(updated_at_min=updated_at_min, updated_at_max=updated_at_max, limit=limit, offset=offset)

    @mcp.tool(annotations=read)
    def get_coach_application(affiliate_id: int) -> dict:
        """Get one complete application, including Glimp form fields, consent and original image metadata."""
        a = core.get_application(affiliate_id, **upstream)
        if remote:
            clean_asset_urls(a)
            # Known mapped fields are enough; do not expose arbitrary signup fields remotely.
            a.pop('signup_data', None)
            a.pop('approved_at', None)
        return a

    @mcp.tool(annotations=read)
    def get_coach_assets(affiliate_id: int) -> dict:
        """Return original photo and company logo URLs and metadata. URLs can be downloaded directly by an authorized workflow."""
        a = core.get_application(affiliate_id, **upstream)
        if remote: clean_asset_urls(a)
        return {'affiliate_id': affiliate_id, 'assets':a['assets'], 'missing_assets':a['missing_assets']}

    if not remote:
        @mcp.tool(annotations=read)
        def list_recently_approved_coaches(approved_at_min: str, approved_at_max: str | None = None,
                                          limit: int = 50, offset: int = 0) -> dict:
            """List currently approved affiliates by actual approved_at. Filtering is local to each page. Follow next_offset even if no rows match. Unknown approval dates are excluded. Verify coach eligibility separately."""
            data = page(status='approved', approved_at_min=approved_at_min, approved_at_max=approved_at_max,
                        limit=limit, offset=offset)
            matches = [{key: row[key] for key in ('id', 'name', 'status', 'approved_at')}
                       for row in data['affiliates']]
            return {'affiliates': matches, 'scanned_count': data['page_count'],
                    'matched_count': len(matches), 'next_offset': data['next_offset']}

        @mcp.tool(annotations=read)
        def list_coach_referral_coupons(affiliate_id: int, limit: int = 50, offset: int = 0) -> dict:
            """List referral coupons assigned to one affiliate. Follow next_offset to fetch more."""
            return admin.list_referral_coupons(affiliate_id, limit=limit, offset=offset)

        @mcp.tool(annotations=read)
        def get_coach_tags(affiliate_id: int) -> dict:
            """Read the GoAffPro tags assigned to one affiliate."""
            return admin.get_tags(affiliate_id)

    if not remote and mock_transport is None:
        @mcp.tool()
        def download_coach_assets(affiliate_id: int) -> dict:
            """Local-only: download originals to the configured private filesystem. Not a cloud transfer."""
            return core.download_assets(affiliate_id)

    if mock_transport is not None:
        simulated = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                                    idempotentHint=True, openWorldHint=False)

        @mcp.tool(annotations=simulated)
        def simulate_assign_referral_coupon(affiliate_id: int, code: str,
                                            discount_type: Literal['percentage', 'fixed_amount', 'free_shipping'],
                                            discount_value: float) -> dict:
            """Simulate assigning an existing store coupon to one affiliate."""
            return admin.assign_referral_coupon(affiliate_id, code, discount_type, discount_value)

        @mcp.tool(annotations=simulated)
        def simulate_remove_referral_coupon(affiliate_id: int, code: str) -> dict:
            """Simulate removing one referral coupon assignment from an affiliate."""
            return admin.remove_referral_coupon(affiliate_id, code)

        @mcp.tool(annotations=simulated)
        def simulate_change_coach_tag(affiliate_id: int, tag: str, action: Literal['add', 'remove']) -> dict:
            """Simulate adding or removing one affiliate tag while retaining the other tags."""
            return admin.change_tag(affiliate_id, tag, action)

        @mcp.tool(annotations=simulated)
        def simulate_set_coach_status(affiliate_id: int, status: Literal['pending', 'approved']) -> dict:
            """Simulate changing one affiliate between pending and approved."""
            return admin.set_status(affiliate_id, status)
    return mcp

def main():
    from .secrets import api_key
    api_key()
    transport = os.environ.get('GLIMP_MCP_TRANSPORT','stdio')
    if transport not in ('stdio','streamable-http'):
        raise SystemExit('Use stdio or streamable-http (loopback only)')
    profile = os.environ.get('GLIMP_MCP_PROFILE', 'local')
    if profile not in ('local', 'tunnel'):
        raise SystemExit('Use local or tunnel profile')
    create_server(remote=(profile == 'tunnel')).run(transport=transport)

if __name__ == '__main__':
    main()
