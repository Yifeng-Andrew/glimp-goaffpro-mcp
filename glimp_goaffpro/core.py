import json
import os
import tempfile
import hashlib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from .secrets import api_key

API = 'https://api.goaffpro.com/v1/admin/affiliates'
FIELDS = 'id,name,email,phone,city,avatar,signup_data,status,created_at,updated_at,approved_at,group_id'
STATUSES = {'pending', 'approved', 'invited', 'rejected'}
MAX_BYTES = 30 * 1024 * 1024
EXT = {'image/jpeg': '.jpg', 'image/png': '.png', 'image/svg+xml': '.svg', 'image/webp': '.webp', 'image/gif': '.gif'}


def mapping():
    p = Path(os.environ.get('GLIMP_FIELD_MAP', str(Path(__file__).with_name('field_map.json'))))
    return json.loads(p.read_text(encoding='utf-8'))


def date_param(value):
    if value is None:
        return None
    try:
        d = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if d.tzinfo is None:
            raise ValueError()
    except (ValueError, AttributeError):
        raise ValueError('Use an ISO 8601 timestamp with timezone, e.g. 2026-12-01T00:00:00Z') from None
    return value


def affiliate_id(value):
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError('Affiliate ID must be a positive integer')
    return value


def list_page(*, token=None, transport=None, status=None, created_at_min=None,
              updated_at_min=None, created_at_max=None, updated_at_max=None,
              approved_at_min=None, approved_at_max=None, group_id=None, id=None,
              limit=50, offset=0):
    if not 1 <= limit <= 100 or offset < 0:
        raise ValueError('limit must be 1–100 and offset >= 0')
    if status is not None and status not in STATUSES:
        raise ValueError('Invalid affiliate status')
    key = token or api_key()
    params = dict(fields=FIELDS, limit=limit, offset=offset)
    if id is not None:
        params['id'] = affiliate_id(id)
    if status is not None:
        params['status'] = status
    for k,v in [('created_at_min', created_at_min), ('created_at_max', created_at_max),
                ('updated_at_min', updated_at_min), ('updated_at_max', updated_at_max)]:
        if v is not None:
            params[k] = date_param(v)
    approval_min = datetime.fromisoformat(date_param(approved_at_min)) if approved_at_min is not None else None
    approval_max = datetime.fromisoformat(date_param(approved_at_max)) if approved_at_max is not None else None
    if approval_min is not None and approval_max is not None and approval_min > approval_max:
        raise ValueError('approved_at_min must be at or before approved_at_max')
    try:
        with httpx.Client(timeout=httpx.Timeout(12, connect=4), follow_redirects=False, transport=transport, trust_env=False) as client:
            r = client.get(API, params=params, headers={'x-goaffpro-access-token': key, 'Accept': 'application/json'})
            r.raise_for_status()
            payload = r.json()
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f'GoAffPro returned HTTP {e.response.status_code}') from None
    except (httpx.RequestError, ValueError):
        raise RuntimeError('GoAffPro network or JSON response error') from None
    if not isinstance(payload, dict) or not isinstance(payload.get('affiliates'), list):
        raise RuntimeError('Unexpected GoAffPro response schema')
    rows = payload['affiliates']
    if any(not isinstance(row, dict) or not isinstance(row.get('id'), int) for row in rows):
        raise RuntimeError('Missing or invalid affiliate ID in response')
    if id is not None and any(row['id'] != id for row in rows):
        raise RuntimeError('GoAffPro returned an unexpected affiliate ID')
    if status and any(row.get('status') != status for row in rows):
        raise RuntimeError('GoAffPro status filter was not respected')
    for key, bound, is_min in [('created_at',created_at_min,True),('created_at',created_at_max,False),
                               ('updated_at',updated_at_min,True),('updated_at',updated_at_max,False)]:
        if bound is None: continue
        for row in rows:
            try:
                observed = datetime.fromisoformat(row[key].replace('Z','+00:00'))
                cutoff = datetime.fromisoformat(bound.replace('Z','+00:00'))
                if (is_min and observed < cutoff) or (not is_min and observed > cutoff):
                    raise ValueError()
            except (KeyError, ValueError, TypeError, AttributeError):
                raise RuntimeError(f'GoAffPro {key} filter could not be verified') from None
    total = payload.get('total_results')
    next_offset = offset + len(rows) if len(rows) == limit else None
    if isinstance(total,int):
        if offset + len(rows) >= total:
            next_offset = None
        elif rows:
            next_offset = offset + len(rows)
        else:
            raise RuntimeError('Unexpected empty page before total_results')
    # Group filter is local to this page, not a server-side filter. Preserve pagination.
    selected = rows if group_id is None else [x for x in rows if x.get('group_id') == group_id]
    if approval_min is not None or approval_max is not None:
        selected = [row for row in selected if in_approval_window(row.get('approved_at'), approval_min, approval_max)]
    return {'affiliates': [normalize(x) for x in selected], 'total_results': total,
            'page_count': len(rows), 'returned_count': len(selected), 'next_offset': next_offset,
            'group_filter_local': group_id is not None}


def in_approval_window(value, minimum, maximum):
    if value is None:
        return False
    try:
        approved = datetime.fromisoformat(date_param(value))
    except (ValueError, TypeError):
        raise RuntimeError('GoAffPro returned an invalid approved_at timestamp') from None
    return (minimum is None or approved >= minimum) and (maximum is None or approved <= maximum)


def normalize(row):
    raw = row.get('signup_data')
    if isinstance(raw, str):
        try: raw = json.loads(raw)
        except ValueError: raise RuntimeError('Invalid signup_data JSON') from None
    if raw is None: raw = {}
    if not isinstance(raw, dict): raise RuntimeError('Invalid signup_data schema')
    fields = mapping()
    def val(k):
        entry = raw.get(fields[k], {})
        return entry.get('value') if isinstance(entry, dict) else None
    def yes(k):
        v = val(k)
        if isinstance(v, list):
            return True if v == ["Yes"] else False if v == ["No"] else None
        if isinstance(v, str):
            return v == 'Yes' if v in ('Yes','No') else None
        return None
    photo = row.get('avatar')
    if not isinstance(photo,dict) or not photo.get('url'):
        candidate = raw.get('profile_photo', {})
        photo = candidate.get('value') if isinstance(candidate,dict) else None
    logo = val('company_logo')
    def asset(a):
        if not isinstance(a,dict) or not a.get('url'): return None
        return {k:a[k] for k in ('url','width','height','size','mimetype','originalname','key') if k in a}
    assets = {'profile_photo':asset(photo),'company_logo':asset(logo)}
    out = {k:row.get(k) for k in ('id','name','email','phone','city','status','created_at','updated_at','approved_at','group_id')}
    out.update(assets=assets, kvk=val('kvk'), vat=val('vat'), website_consent=yes('website_consent'),
               dashboard_requested=yes('dashboard_requested'), monthly_new_clients=val('monthly_new_clients'),
               acquisition_source=val('acquisition_source'), signup_data=raw)
    out['missing_assets'] = [k for k,v in assets.items() if not v]
    out['website_ready_candidate'] = (out['status']=='approved' and out['website_consent'] is True and not out['missing_assets'])
    return out


def get_application(id, **kwargs):
    rows = list_page(id=affiliate_id(id), limit=1, **kwargs)['affiliates']
    if len(rows) != 1: raise RuntimeError('Affiliate not found')
    return rows[0]


def check_url(url):
    p = urlsplit(url)
    if p.scheme != 'https' or p.hostname != 'creatives.goaffpro.com' or p.port not in (443,None) or p.username or p.password:
        raise ValueError('Asset URL must use HTTPS on creatives.goaffpro.com')
    return url


def save_asset(name, asset, directory, *, transport=None):
    if not asset: return {'status':'missing'}
    url = check_url(asset['url'])
    tmp = None
    try:
        # Never pass the GoAffPro API key to the CDN. No redirects.
        with httpx.Client(timeout=60, follow_redirects=False, transport=transport, trust_env=False) as client:
            with client.stream('GET', url) as r:
                r.raise_for_status()
                mime = r.headers.get('content-type','').split(';')[0].strip().lower()
                if mime not in EXT: raise ValueError('Unexpected asset content type')
                if asset.get('mimetype') and mime != asset['mimetype'].lower():
                    raise ValueError('Asset MIME type differs from GoAffPro metadata')
                expected = asset.get('size')
                if isinstance(expected,int) and expected > MAX_BYTES: raise ValueError('Asset exceeds 30 MiB')
                path = directory / (name+EXT[mime])
                h = hashlib.sha256(); size = 0
                with tempfile.NamedTemporaryFile(dir=directory, delete=False) as f:
                    tmp = Path(f.name)
                    for chunk in r.iter_bytes():
                        size += len(chunk)
                        if size > MAX_BYTES: raise ValueError('Asset exceeds 30 MiB')
                        h.update(chunk); f.write(chunk)
                if size == 0 or (isinstance(expected,int) and size != expected):
                    raise ValueError('Asset length differs from GoAffPro metadata or is empty')
                # Avoid overwriting previously downloaded files; same bytes are idempotent.
                if path.exists():
                    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != h.hexdigest():
                        raise ValueError('Different asset already exists; preserve old file and use a new intake directory')
                else:
                    os.link(tmp, path)
                return {'status':'downloaded','path':str(path),'sha256':h.hexdigest(),'bytes':size,'mimetype':mime}
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f'Asset HTTP {e.response.status_code}') from None
    except httpx.RequestError:
        raise RuntimeError('Asset network error') from None
    finally:
        if tmp is not None: tmp.unlink(missing_ok=True)


def download_assets(id, *, root=None, api_transport=None, asset_transport=None, token=None):
    app = get_application(id, transport=api_transport, token=token)
    base = Path(root or os.environ.get('GLIMP_ASSET_DIR', str(Path.home() / '.glimp-goaffpro' / 'coach-assets'))).expanduser().resolve()
    directory = base / str(affiliate_id(id))
    directory.mkdir(mode=0o700,parents=True,exist_ok=True)
    if directory.is_symlink(): raise ValueError('Unsafe asset directory')
    results = {}
    for name, asset in app['assets'].items():
        try: results[name] = save_asset(name,asset,directory,transport=asset_transport)
        except (ValueError, RuntimeError, OSError) as e: results[name] = {'status':'error','message':str(e)}
    return {'affiliate_id':id,'assets':results,'complete':all(x['status']=='downloaded' for x in results.values()),
            'storage':'MCP server local filesystem; not a Google Drive upload'}
