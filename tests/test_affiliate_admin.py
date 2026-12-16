import asyncio
import json

import httpx
import pytest

from glimp_goaffpro.affiliate_admin import AffiliateAdmin
from glimp_goaffpro.core import list_page
from glimp_goaffpro.server import create_server


def test_approval_window_uses_approved_at_and_keeps_source_pagination():
    def respond(request):
        assert request.url.params['status'] == 'approved'
        assert 'approved_at' in request.url.params['fields'].split(',')
        assert 'approved_at_min' not in request.url.params
        return httpx.Response(200, json={'total_results': 3, 'affiliates': [
            {'id': 42, 'status': 'approved', 'approved_at': None, 'updated_at': '2026-12-16T12:00:00Z'},
            {'id': 43, 'status': 'approved', 'approved_at': '2026-12-16T11:00:00+01:00'},
        ]})

    transport = httpx.MockTransport(respond)
    kwargs = {'status': 'approved', 'limit': 2, 'token': 'mock', 'transport': transport}
    result = list_page(approved_at_min='2026-12-16T10:00:00Z', approved_at_max='2026-12-16T10:00:00Z', **kwargs)
    assert [row['id'] for row in result['affiliates']] == [43]
    assert result['affiliates'][0]['approved_at'] == '2026-12-16T11:00:00+01:00'
    assert result['next_offset'] == 2
    result = list_page(approved_at_min='2026-12-17T00:00:00Z', **kwargs)
    assert not result['affiliates'] and result['next_offset'] == 2


def test_live_writes_are_blocked_before_retrieving_credential(monkeypatch):
    def credential_access():
        pytest.fail('A write without a mock transport must not retrieve credentials')

    monkeypatch.setattr('glimp_goaffpro.affiliate_admin.api_key', credential_access)
    admin = AffiliateAdmin()
    for action, args in [
        (admin.assign_referral_coupon, (42, 'TEST10', 'percentage', 10)),
        (admin.remove_referral_coupon, (42, 'TEST10')),
        (admin.change_tag, (42, 'reviewed', 'add')),
        (admin.set_status, (42, 'approved')),
    ]:
        with pytest.raises(RuntimeError, match='only with a mock transport'):
            action(*args)


def test_referral_scope_is_enforced():
    def respond(request):
        assert request.url.params['affiliate_id'] == '42'
        assert request.url.params['type'] == 'referral'
        return httpx.Response(200, json={'coupons': [{'affiliate_id': 42, 'code': 'PERSONAL', 'type': 'personal'}]})

    admin = AffiliateAdmin(mock_transport=httpx.MockTransport(respond))
    with pytest.raises(RuntimeError, match='outside the requested referral scope'):
        admin.list_referral_coupons(42)


def test_coupon_assign_and_remove_use_mock_and_verify_referral_scope():
    coupons = []
    writes = []

    def respond(request):
        assert request.headers['x-goaffpro-access-token'] == 'goaffpro-mock-token'
        if request.method == 'GET':
            assert request.url.path == '/v1/admin/coupons'
            assert request.url.params['affiliate_id'] == '42'
            assert request.url.params['type'] == 'referral'
            assert request.url.params['code'] == 'TEST 10'
        elif request.method == 'POST':
            assert request.url.path == '/v1/admin/affiliates/42/coupons'
            body = json.loads(request.content)
            assert body == {'coupon': {'code': 'TEST 10', 'discount_type': 'percentage', 'discount_value': 10}}
            coupons.append({**body['coupon'], 'affiliate_id': 42, 'type': 'referral'})
            writes.append('assign')
        elif request.method == 'DELETE':
            assert request.url.raw_path == b'/v1/admin/affiliates/42/coupons/TEST%2010'
            coupons.clear()
            writes.append('remove')
        else:
            pytest.fail(f'Unexpected mock method {request.method}')
        return httpx.Response(200, json={'coupons': coupons})

    admin = AffiliateAdmin(mock_transport=httpx.MockTransport(respond))
    assert admin.assign_referral_coupon(42, 'TEST 10', 'percentage', 10)['changed']
    assert not admin.assign_referral_coupon(42, 'TEST 10', 'percentage', 10)['changed']
    with pytest.raises(RuntimeError, match='different'):
        admin.assign_referral_coupon(42, 'TEST 10', 'percentage', 20)
    assert admin.remove_referral_coupon(42, 'TEST 10')['changed']
    assert not admin.remove_referral_coupon(42, 'TEST 10')['changed']
    assert writes == ['assign', 'remove']


def test_tag_changes_keep_unrelated_tags_and_skip_duplicate_add():
    tags = ['coach', 'newsletter']
    writes = []

    def respond(request):
        assert request.url.path == '/v1/admin/affiliates/42/tags'
        if request.method == 'PUT':
            tags[:] = json.loads(request.content)['tags']
            writes.append(tags[:])
        else:
            assert request.method == 'GET'
        return httpx.Response(200, json={'tags': tags})

    admin = AffiliateAdmin(mock_transport=httpx.MockTransport(respond))
    assert admin.change_tag(42, 'reviewed', 'add')['tags'] == ['coach', 'newsletter', 'reviewed']
    assert not admin.change_tag(42, 'reviewed', 'add')['changed']
    assert admin.change_tag(42, 'newsletter', 'remove')['tags'] == ['coach', 'reviewed']
    assert writes == [['coach', 'newsletter', 'reviewed'], ['coach', 'reviewed']]


def test_mock_status_transitions_and_read_back():
    status = 'pending'
    writes = []

    def respond(request):
        nonlocal status
        if request.method == 'PATCH':
            assert request.url.path == '/v1/admin/affiliates/42'
            body = json.loads(request.content)
            assert set(body) == {'status'}
            status = body['status']
            writes.append(status)
            return httpx.Response(200, json=body)
        assert request.method == 'GET'
        assert request.url.params['id'] == '42'
        return httpx.Response(200, json={'affiliates': [{'id': 42, 'status': status}]})

    admin = AffiliateAdmin(mock_transport=httpx.MockTransport(respond))
    assert admin.set_status(42, 'approved')['previous_status'] == 'pending'
    assert not admin.set_status(42, 'approved')['changed']
    assert admin.set_status(42, 'pending')['status'] == 'pending'
    with pytest.raises(ValueError, match='pending or approved'):
        admin.set_status(42, 'rejected')
    status = 'invited'
    with pytest.raises(RuntimeError, match='Only transitions'):
        admin.set_status(42, 'approved')
    assert writes == ['approved', 'pending']


def test_local_and_tunnel_do_not_register_write_simulation():
    local = {tool.name for tool in asyncio.run(create_server().list_tools())}
    tunnel = {tool.name for tool in asyncio.run(create_server(remote=True).list_tools())}
    assert local - tunnel == {
        'download_coach_assets', 'list_recently_approved_coaches', 'list_coach_referral_coupons', 'get_coach_tags',
    }
    assert len(local) == 11 and len(tunnel) == 7
    mock_transport = httpx.MockTransport(lambda _: pytest.fail('Tool discovery must not send requests'))
    mock = {tool.name for tool in asyncio.run(create_server(mock_transport=mock_transport).list_tools())}
    assert mock - local == {
        'simulate_assign_referral_coupon', 'simulate_remove_referral_coupon',
        'simulate_change_coach_tag', 'simulate_set_coach_status',
    }
    with pytest.raises(ValueError, match='local only'):
        create_server(remote=True, mock_transport=mock_transport)
