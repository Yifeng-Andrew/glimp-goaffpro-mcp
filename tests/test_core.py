import json
from pathlib import Path
import httpx
import unittest
from tempfile import TemporaryDirectory
from glimp_goaffpro import core

PHOTO = b'\xff\xd8mock photo\xff\xd9'
LOGO = b'\x89PNG\r\n\x1a\nmock logo'
ROW = {'id':123,'name':'Example Coach','email':'coach@example.test','city':'Delft','phone':None,
       'status':'approved','created_at':'2026-12-14T16:48:26.000Z','updated_at':'2026-12-15T13:13:18.000Z','group_id':None,
       'avatar':{'url':'https://creatives.goaffpro.com/test/photo.jpg','size':len(PHOTO),'width':3543,'height':5312,'mimetype':'image/jpeg'},
       'signup_data':{'btvirqvbnf':{'label':'Company Logo (svg)','value':{'url':'https://creatives.goaffpro.com/test/logo.png','size':len(LOGO),'mimetype':'image/png','originalname':'logo.png'}},
                      'gbqdzqpbzh':{'value':['Yes']},'lbefepnflh':{'value':['Yes']}}}

def api(rows=None, total=1):
    def respond(r):
        assert r.method=='GET' and str(r.url).startswith(core.API)
        assert r.headers['x-goaffpro-access-token']=='test-key'
        assert 'signup_data' in r.url.params['fields']
        return httpx.Response(200,json={'affiliates':[ROW] if rows is None else rows,'total_results':total})
    return httpx.MockTransport(respond)

def assets(r):
    assert 'x-goaffpro-access-token' not in r.headers and 'authorization' not in r.headers
    assert r.url.host=='creatives.goaffpro.com'
    data,mime=(PHOTO,'image/jpeg') if r.url.path.endswith('.jpg') else (LOGO,'image/png')
    return httpx.Response(200,headers={'content-type':mime},content=data)


class CoreTests(unittest.TestCase):
    def test_mapping(self):
        a=core.get_application(123,token='test-key',transport=api())
        assert a['assets']['profile_photo']['width']==3543
        assert a['assets']['company_logo']['originalname']=='logo.png'
        assert a['website_ready_candidate'] and a['dashboard_requested']


    def test_json_string_fallback(self):
        a=core.normalize({**ROW,'avatar':None,'signup_data':json.dumps({**ROW['signup_data'],'profile_photo':{'value':ROW['avatar']}})})
        assert a['assets']['profile_photo']['url']==ROW['avatar']['url']


    def test_missing_consent(self):
        a=core.normalize({**ROW,'signup_data':{}})
        assert a['website_consent'] is None and not a['website_ready_candidate']
        assert a['missing_assets']==['company_logo']


    def test_pending_no_publication(self):
        assert not core.normalize({**ROW,'status':'pending'})['website_ready_candidate']


    def test_pagination_local_group(self):
        page=core.list_page(token='test-key',transport=api(total=3),limit=1,group_id=22)
        assert page['next_offset']==1 and page['returned_count']==0


    def test_time_filter(self):
        page=core.list_page(token='test-key',transport=api(),created_at_min='2026-12-01T00:00:00Z',status='approved')
        assert page['page_count']==1
        with self.assertRaisesRegex(RuntimeError,'filter'):
            core.list_page(token='test-key',transport=api(),created_at_min='2026-12-15T00:00:00Z')


    def test_status_filter_ignored(self):
        with self.assertRaisesRegex(RuntimeError,'status filter'):
            core.list_page(token='test-key',transport=api(),status='pending')


    def test_download_no_auth(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp_path = Path(directory.name)
        out=core.download_assets(123,root=tmp_path,token='test-key',api_transport=api(),asset_transport=httpx.MockTransport(assets))
        assert out['complete'] and Path(out['assets']['profile_photo']['path']).read_bytes()==PHOTO
        assert Path(out['assets']['company_logo']['path']).read_bytes()==LOGO
        assert core.download_assets(123,root=tmp_path,token='test-key',api_transport=api(),asset_transport=httpx.MockTransport(assets))['complete']


    def test_block_external_urls(self):
        for url in ['http://creatives.goaffpro.com/a','https://evil.example/a','https://creatives.goaffpro.com.evil.example/a','https://user@creatives.goaffpro.com/a']:
            with self.subTest(url=url), self.assertRaises(ValueError): core.check_url(url)


    def test_invalid_mime(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp_path = Path(directory.name)
        with self.assertRaisesRegex(ValueError,'content type'):
            core.save_asset('company_logo',ROW['avatar'],tmp_path,transport=httpx.MockTransport(lambda r:httpx.Response(200,headers={'content-type':'text/html'},content=b'bad')))


    def test_error_does_not_expose_secret(self):
        with self.assertRaisesRegex(RuntimeError,'HTTP 401') as exc:
            core.list_page(token='secret-test-token',transport=httpx.MockTransport(lambda r:httpx.Response(401,text='secret-test-token')))
        assert 'secret-test-token' not in str(exc.exception)


    def test_changed_asset_preserved(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        tmp_path = Path(directory.name)
        p=tmp_path/'profile_photo.jpg'; p.write_bytes(b'old')
        with self.assertRaisesRegex(ValueError,'already exists'):
            core.save_asset('profile_photo',ROW['avatar'],tmp_path,transport=httpx.MockTransport(assets))
        assert p.read_bytes()==b'old'
