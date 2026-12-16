"""Affiliate administration reads and mock-only mutation prototypes."""
import math
from urllib.parse import quote

import httpx

from .core import API, affiliate_id
from .secrets import api_key

ADMIN = API.removesuffix('/affiliates')
DISCOUNT_TYPES = {'percentage', 'fixed_amount', 'free_shipping'}
COACH_STATUSES = {'pending', 'approved'}


class AffiliateAdmin:
    def __init__(self, *, mock_transport=None, allow_live_writes=False, write_allowlist=None):
        if mock_transport is not None and not isinstance(mock_transport, httpx.MockTransport):
            raise TypeError('Affiliate write testing requires an HTTP mock transport')
        self._mock_transport = mock_transport
        self._allow_live_writes = bool(allow_live_writes)
        self._write_allowlist = (
            frozenset(affiliate_id(x) for x in write_allowlist)
            if write_allowlist is not None
            else None
        )

    def _require_write_allowed(self, affiliate=None):
        if self._mock_transport is None:
            if not self._allow_live_writes:
                raise RuntimeError('Affiliate writes are available only with a mock transport')
            if affiliate is not None and self._write_allowlist is not None:
                aid = affiliate_id(affiliate)
                if aid not in self._write_allowlist:
                    raise PermissionError(f'Affiliate {aid} is not in WRITE_ALLOWLIST_IDS')

    def _request(self, method, path, *, params=None, body=None):
        if method != 'GET':
            self._require_write_allowed()
        token = 'goaffpro-mock-token' if self._mock_transport is not None else api_key()
        try:
            with httpx.Client(timeout=httpx.Timeout(12, connect=4), follow_redirects=False,
                              transport=self._mock_transport, trust_env=False) as client:
                response = client.request(method, f'{ADMIN}/{path}', params=params, json=body,
                                          headers={'x-goaffpro-access-token': token, 'Accept': 'application/json'})
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPStatusError as err:
            raise RuntimeError(f'GoAffPro returned HTTP {err.response.status_code}') from None
        except (httpx.RequestError, ValueError):
            raise RuntimeError('GoAffPro network or JSON response error') from None
        if not isinstance(data, dict):
            raise RuntimeError('Unexpected GoAffPro response schema')
        return data

    def list_referral_coupons(self, affiliate, *, limit=50, offset=0, code=None):
        affiliate = affiliate_id(affiliate)
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError('limit must be 1–100 and offset >= 0')
        params = {'affiliate_id': affiliate, 'type': 'referral', 'limit': limit, 'offset': offset}
        if code is not None:
            params['code'] = code
        rows = self._request('GET', 'coupons', params=params).get('coupons')
        if not isinstance(rows, list) or len(rows) > limit:
            raise RuntimeError('Unexpected GoAffPro coupon response schema')
        coupons = []
        for row in rows:
            if (not isinstance(row, dict) or type(row.get('affiliate_id')) is not int or
                    row['affiliate_id'] != affiliate or row.get('type') != 'referral' or
                    not isinstance(row.get('code'), str) or not row['code'].strip()):
                raise RuntimeError('GoAffPro returned a coupon outside the requested referral scope')
            if code is not None and row['code'].casefold() != code.casefold():
                raise RuntimeError('GoAffPro returned a coupon outside the requested code filter')
            coupons.append({key: row.get(key) for key in ('code', 'discount_type', 'discount_value')})
        return {'affiliate_id': affiliate, 'coupons': coupons,
                'next_offset': offset + len(rows) if len(rows) == limit else None}

    @staticmethod
    def _tags(data):
        tags = data.get('tags')
        if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag for tag in tags):
            raise RuntimeError('Unexpected GoAffPro tag response schema')
        return tags

    def get_tags(self, affiliate):
        affiliate = affiliate_id(affiliate)
        return {'affiliate_id': affiliate,
                'tags': self._tags(self._request('GET', f'affiliates/{affiliate}/tags'))}

    def assign_referral_coupon(self, affiliate, code, discount_type, discount_value):
        self._require_write_allowed(affiliate)
        affiliate = affiliate_id(affiliate)
        code = self._coupon_code(code)
        if discount_type not in DISCOUNT_TYPES:
            raise ValueError('Invalid GoAffPro discount type')
        if (type(discount_value) not in (int, float) or not math.isfinite(discount_value) or
                discount_value < 0 or (discount_type == 'percentage' and discount_value > 100)):
            raise ValueError('Invalid discount value')
        coupon = {'code': code, 'discount_type': discount_type, 'discount_value': discount_value}
        existing = self.list_referral_coupons(affiliate, code=code)['coupons']
        if existing:
            if len(existing) != 1 or any(existing[0][field] != coupon[field]
                                         for field in ('discount_type', 'discount_value')):
                raise RuntimeError('This affiliate already has the coupon with different or ambiguous settings')
            return {'affiliate_id': affiliate, 'code': existing[0]['code'], 'changed': False}
        # Object form assigns an existing code only. String form can create a store discount.
        self._request('POST', f'affiliates/{affiliate}/coupons', body={'coupon': coupon})
        assigned = self.list_referral_coupons(affiliate, code=code)['coupons']
        if (len(assigned) != 1 or any(assigned[0][field] != coupon[field]
                                      for field in ('discount_type', 'discount_value'))):
            raise RuntimeError('GoAffPro did not confirm the requested referral coupon assignment')
        return {'affiliate_id': affiliate, 'code': assigned[0]['code'], 'changed': True}

    def remove_referral_coupon(self, affiliate, code):
        self._require_write_allowed(affiliate)
        affiliate = affiliate_id(affiliate)
        code = self._coupon_code(code)
        existing = self.list_referral_coupons(affiliate, code=code)['coupons']
        if not existing:
            return {'affiliate_id': affiliate, 'code': code, 'changed': False}
        if len(existing) != 1:
            raise RuntimeError('GoAffPro returned an ambiguous referral coupon')
        code = self._coupon_code(existing[0]['code'])
        self._request('DELETE', f'affiliates/{affiliate}/coupons/{quote(code, safe="")}')
        if self.list_referral_coupons(affiliate, code=code)['coupons']:
            raise RuntimeError('GoAffPro did not confirm removal of the referral coupon')
        return {'affiliate_id': affiliate, 'code': code, 'changed': True}

    @staticmethod
    def _coupon_code(code):
        if not isinstance(code, str) or not code.strip() or code.strip() in {'.', '..'} or any(
                ord(char) < 32 or char in '/\\' for char in code):
            raise ValueError('Provide a coupon code without path separators or control characters')
        return code.strip()

    def change_tag(self, affiliate, tag, action):
        self._require_write_allowed(affiliate)
        affiliate = affiliate_id(affiliate)
        if not isinstance(tag, str) or not tag.strip() or action not in {'add', 'remove'}:
            raise ValueError('Provide a tag and choose add or remove')
        tag = tag.strip()
        tags = self.get_tags(affiliate)['tags']
        if (action == 'add') == (tag in tags):
            return {'affiliate_id': affiliate, 'tags': tags, 'changed': False}
        desired = [*tags, tag] if action == 'add' else [item for item in tags if item != tag]
        updated = self._tags(self._request('PUT', f'affiliates/{affiliate}/tags', body={'tags': desired}))
        if sorted(updated) != sorted(desired):
            raise RuntimeError('GoAffPro did not confirm the requested tag list')
        return {'affiliate_id': affiliate, 'tags': updated, 'changed': True}

    def _status(self, affiliate):
        rows = self._request('GET', 'affiliates', params={
            'id': affiliate, 'limit': 1, 'fields': 'id,status',
        }).get('affiliates')
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) or
                rows[0].get('id') != affiliate or not isinstance(rows[0].get('status'), str)):
            raise RuntimeError('GoAffPro did not return the requested affiliate status')
        return rows[0]['status']

    def set_status(self, affiliate, status):
        self._require_write_allowed(affiliate)
        affiliate = affiliate_id(affiliate)
        if status not in COACH_STATUSES:
            raise ValueError('Target status must be pending or approved')
        previous = self._status(affiliate)
        if previous not in COACH_STATUSES:
            raise RuntimeError('Only transitions between pending and approved are supported')
        if previous != status:
            self._request('PATCH', f'affiliates/{affiliate}', body={'status': status})
            if self._status(affiliate) != status:
                raise RuntimeError('GoAffPro did not confirm the requested status')
        return {'affiliate_id': affiliate, 'previous_status': previous, 'status': status,
                'changed': previous != status}
