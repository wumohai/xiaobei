"""Exercise the business adapter without any real account, relay or media platform."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT/'docker/codex-mcp'),str(ROOT/'test/publish-center')]
import bridge
from stage import configure
from test_publish_center import MockCenter, SCRIPT, KEY

ARTICLE = {'title':'标题', 'body':'正文', 'media':[]}
TARGETS = [{'accountId':'A', 'article':ARTICLE, 'action':'draft'},
           {'accountId':'B', 'versionId':'v2', 'action':'publish'}]


def respond(call):
    op = call['path'].rsplit('/', 1)[-1]
    body = call['body']
    if call['authorization'] != 'Bearer ' + KEY:
        return 401, {'error':{'code':'UNAUTHORIZED'}}
    if op=='accounts':
        return 200, [{'id':'A','platform':'wechat','apiKey':'never'}]
    if op=='upload':
        return 200, {'id':'image-1'}
    if op=='search':
        return 200, [{'id':'v1'}]
    if op=='read':
        return 200, {'id':'v1', **ARTICLE}
    if op=='save':
        return 200, {'id':'v2'}
    if op=='prepare':
        return 200, {'mode':'simulation','confirmation':bridge.temporary_id(),
                     'targets':[{**t,'issues':[]} for t in body['targets']]}
    if op=='submit':
        return 200, {'mode':'simulation','batchId':'batch',
                     'targets':[{'targetId':'t'+t['accountId'],'accountId':t['accountId']} for t in body['targets']]}
    if op in ('status','cancel'):
        return 200, {'targetId':body['targetId'], 'state':'queued' if op=='status' else 'cancelled'}
    return 404, {'error':{'code':'NOT_FOUND'}}


class AdapterLab:
    def __init__(self, path, center):
        self.home = path
        self.now = 0
        self.commands = []
        self.ops = bridge.Operations(path, clock=lambda:self.now, invoke=self.cli, qr=lambda p,k:'iVBORw0KGgoAAA==')
        self.url = center.url
        self.config('alice')
        self.config('bobby')

    def config(self, user, key=KEY):
        folder = self.ops.private/'users'
        folder.mkdir(exist_ok=True)
        (folder/(user+'.json')).write_text(json.dumps({'url':self.url,'apiKey':key}))

    def cli(self, name, *argv, env=None, write=False):
        self.commands.append((name,*argv))
        if name=='publish-center':
            # Run the actual CLI and its actual request/response normalization,
            # replacing only the installed Linux wrapper and the external HTTP endpoint.
            run = subprocess.run
            def wrapped(cmd, **kwargs):
                assert cmd[0]==str(bridge.BIN/'publish-center')
                assert kwargs['env']['PUBLISH_CENTER_URL']==self.url
                assert 'OFB_KEY' not in kwargs['env']
                kwargs['env']['PYTHONUTF8']='1'
                kwargs['env']['NO_PROXY']='127.0.0.1'
                kwargs['cwd']=self.home
                return run([sys.executable,str(SCRIPT),*cmd[1:]],**kwargs)
            with patch.object(bridge.subprocess,'run',wrapped):
                return bridge.command(name,*argv,env=env,write=write)
        if name=='wx-mp-publisher':
            assert write and argv[1:]==('--account','demo','--native')
            file=Path(argv[0])
            assert (file.parent/'cover.png').is_file() and 'cover: cover.png' in file.read_text(encoding='utf-8')
            return {'account':'demo','draft_created':True,'published':False,'media_id':'hidden'}
        if argv[0]=='login':
            if name=='wx-mp-engagement':
                return {'ok':True,'qr_path':'/tmp/qr-wx-mp.png'}
            return {'ok':True, 'qr_verified':True,'qr_path':str(Path(env['WX_CHANNEL_QR_DIR'])/'qr.png')}
        if argv[0]=='login-confirm':
            return {'ok':True,'token':'never'}
        if argv[0]=='list':
            return {'ok':True,'posts':[{'desc':'clip','plays':5,'private':'never'}],
                    'articles':[{'title':'title','metrics':{'likes':8}}], 'notes':[]}
        raise AssertionError(name)


class Tests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.center=self.enterContext(MockCenter(respond))
        self.lab=AdapterLab(Path(directory.name),self.center)
        self.ops=self.lab.ops
        self.addCleanup(self.ops.finish_login)
        self.enterContext(patch.dict(os.environ, {'OFB_KEY':''}))

    def call(self,op,user='alice',device='a',admin=False,**args):
        return self.ops.handle(op,{'user':user,'device':device*64,'admin':admin,'args':args})

    def test_isolation(self):
        self.assertEqual(self.call('capabilities',user='guest'),{'centerConfigured':False})
        with self.assertRaisesRegex(bridge.Problem,'personal_center_not_configured'):
            self.call('accounts',user='guest',space='company')
        with self.assertRaisesRegex(bridge.Problem,'admin_required'):
            self.call('media_posts',platform='wechat',limit=10)
        with self.assertRaisesRegex(bridge.Problem,'relay_not_configured'):
            self.call('media_check',admin=True,platform='xhs')
        with self.assertRaisesRegex(bridge.Problem,'confirmation_required'):
            self.call('media_login',admin=True,platform='wechat')
        with self.assertRaisesRegex(bridge.Problem,'confirmation_required'):
            self.call('submit',previewId='missing')
        with self.assertRaisesRegex(bridge.Problem,'request_expired'):
            bridge.dispatch(self.ops,'cancel',{'sentAt':int(time.time()*1000)-5000})
        self.assertFalse(self.lab.commands)
        self.lab.config('bobby','wrong_key_long_enough')
        with self.assertRaisesRegex(bridge.Problem,'UNAUTHORIZED'):
            self.call('accounts',user='bobby',space='company')

    def test_shared_login(self):
        def start(**kw):
            return self.call('media_login',admin=True,platform='channels',confirmed=True,**kw)
        result=start()
        self.assertIn('png',result)
        with self.assertRaisesRegex(bridge.Problem,'login_in_progress'):
            start(user='bobby')
        args={'platform':'channels','admin':True,'ticket':result['ticket']}
        with self.assertRaisesRegex(bridge.Problem,'ticket_expired'):
            self.call('media_confirm',device='b',**args)
        self.assertEqual(self.call('media_confirm',**args),{'state':'authenticated','platform':'channels'})
        self.assertEqual(self.call('media_posts',admin=True,platform='channels',limit=3)['items'],
                         [{'metrics':{'plays':5},'title':'clip','publishedAt':None}])
        self.assertEqual(self.call('media_posts',admin=True,platform='wechat',limit=1)['items'][0]['metrics'],{'likes':8})
        start()
        self.lab.now+=211
        start()
        self.assertEqual(self.lab.commands[-1][-1],'--refresh')

    def test_media_rejections(self):
        self.ops.invoke=Mock(return_value={'ok':True,'qr_verified':False})
        with self.assertRaisesRegex(bridge.Problem,'qr_not_verified'):
            self.call('media_login',platform='channels',admin=True,confirmed=True)
        self.ops.invoke=Mock(return_value={'ok':True,'already_logged_in':True})
        self.assertEqual(self.call('media_login',platform='channels',admin=True,confirmed=True)['state'],'authenticated')
        os.environ['OFB_KEY']='test'
        with patch.object(bridge,'start_creator',side_effect=lambda d:(None,{'ok':True,'qr_path':str(d/'code.png')})):
            ticket=self.call('media_login',platform='xhs',admin=True,confirmed=True)['ticket']
        self.lab.now=211
        with self.assertRaisesRegex(bridge.Problem,'ticket_expired'):
            self.call('media_confirm',platform='xhs',admin=True,ticket=ticket)

    def upload(self):
        buffer=io.BytesIO()
        Image.new('RGB',(16,16)).save(buffer,'PNG')
        data=base64.b64encode(buffer.getvalue()).decode()
        upload=bridge.temporary_id()
        with self.assertRaisesRegex(bridge.Problem,'part_order'):
            self.call('upload_part',index=1,uploadId=upload,final=True,data=data[4:])
        self.call('upload_part',index=0,uploadId=upload,final=False,data=data[:4])
        args={'index':1,'uploadId':upload,'final':True,'data':data[4:]}
        value=self.call('upload_part',**args)
        self.assertEqual(self.call('upload_part',**args),value)
        return value['assetId']

    def test_native(self):
        os.environ['OFB_KEY']='test'
        folder=self.lab.home/'wx-mp-publisher'
        folder.mkdir()
        (folder/'accounts.json').write_text(json.dumps({'accounts':[{'alias':'demo','appId':'fake','appSecret':'never'}]}))
        self.assertEqual(self.call('capabilities',admin=True)['wechatDraftAliases'],['demo'])
        asset=self.upload()
        with self.assertRaisesRegex(bridge.Problem,'asset_expired'):
            self.call('upload',device='c',confirmed=True,assetId=asset)
        args={'admin':True,'alias':'demo','title':'Example','assetId':asset}
        with self.assertRaisesRegex(bridge.Problem,'text_only'):
            self.call('draft_prepare',body='![photo](other.png)',**args)
        plan=self.call('draft_prepare',body='Body',**args)
        self.assertFalse(self.lab.commands)
        submit={'admin':True,'confirmed':True,'previewId':plan['previewId']}
        with self.assertRaisesRegex(bridge.Problem,'preview_expired'):
            self.call('draft_submit',device='b',**submit)
        self.assertEqual(self.call('draft_submit',**submit),{'draft_created':True,'published':False,'account':'demo'})
        with self.assertRaisesRegex(bridge.Problem,'preview_expired'):
            self.call('draft_submit',**submit)

        plan=self.call('draft_prepare',body='Hello',**args)
        (folder/'accounts.json').write_text(json.dumps({'accounts':[{'alias':'demo','appId':'different','appSecret':'never'}]}))
        with self.assertRaisesRegex(bridge.Problem,'configuration_changed'):
            self.call('draft_submit',admin=True,confirmed=True,previewId=plan['previewId'])

    def test_center(self):
        args={'space':'company'}
        self.assertEqual(self.call('accounts',**args)['result'],[{'id':'A','platform':'wechat'}])
        self.assertEqual(self.call('search',query='title',**args)['result'][0]['id'],'v1')
        self.assertEqual(self.call('read',version='v1',**args)['body'],ARTICLE['body'])
        self.assertEqual(self.call('save',article=ARTICLE,previous='v1',confirmed=True,**args)['id'],'v2')
        self.assertEqual(self.call('upload',assetId=self.upload(),confirmed=True)['id'],'image-1')
        preview=self.call('prepare',targets=TARGETS,**args)
        self.assertNotIn('confirmation',json.dumps(preview))
        self.assertEqual(preview['mode'],'simulation')
        request={'confirmed':True,'previewId':preview['previewId']}
        with self.assertRaisesRegex(bridge.Problem,'preview_expired'):
            self.call('submit',user='bobby',**request)
        with self.assertRaisesRegex(bridge.Problem,'preview_expired'):
            self.call('submit',device='b',**request)
        result=self.call('submit',**request)
        self.assertNotIn('confirmation',json.dumps(result))
        self.assertEqual(result['batchId'],'batch')
        self.assertEqual(self.center.calls[-1]['body']['targets'],TARGETS)
        with self.assertRaisesRegex(bridge.Problem,'preview_expired'):
            self.call('submit',**request)
        self.assertEqual(self.call('status',target='tA',**args)['latestStatus']['state'],'queued')
        self.assertEqual(len(self.call('receipts',**args)['result']),2)
        self.assertEqual(self.call('receipts',user='bobby',**args)['result'],[])
        self.assertEqual(self.call('cancel',target='tA',confirmed=True,**args)['state'],'cancelled')
        self.assertEqual(sum(c['path'].endswith('/submit') for c in self.center.calls),1)

    def test_preview_invalidation(self):
        def plan():
            return self.call('prepare',targets=TARGETS,space='company')['previewId']
        old=plan()
        self.lab.now+=601
        with self.assertRaisesRegex(bridge.Problem,'preview_expired'):
            self.call('submit',previewId=old,confirmed=True)
        edited=plan()
        for file in self.ops.private.rglob('confirmations/*.json'):
            file.write_text('{}')
        with self.assertRaisesRegex(bridge.Problem,'preview_changed'):
            self.call('submit',previewId=edited,confirmed=True)
        current=plan()
        self.lab.config('alice','reconfigured_test_123456')
        with self.assertRaisesRegex(bridge.Problem,'configuration_changed'):
            self.call('submit',previewId=current,confirmed=True)
        self.assertFalse(any(c['path'].endswith('/submit') for c in self.center.calls))

    def test_overlay(self):
        files={'compose.yaml':'      - ./edge/relay:/run/relay\n',
               'edge/compose.yaml':'    - ./mcp-state:/data\n    - ./relay:/run/relay:ro\n',
               'edge/proxy/routes.caddy':'@mcpApi path /mcp /token /register\nhandle @mcpApi {\n    request_body {\n        max_size 16KB\n    }\n}\n@mcpBrowser path /codex/consent\n',
               'xb-work/start.sh':'relay=$!\nkill -TERM "$gateway" "$relay" "$member"\nwait -n "$gateway" "$relay" "$member"'}
        configure(files)
        self.assertEqual(files['xb-work/start.sh'].count('"$ops"'),2)
        self.assertIn('/run/xb-ops:ro',files['edge/compose.yaml'])
        self.assertIn('@mcpApi path /token /register',files['edge/proxy/routes.caddy'])
        self.assertEqual(files['edge/proxy/routes.caddy'].count('max_size 16KB'),1)
        self.assertEqual(files['edge/proxy/routes.caddy'].count('max_size 256KiB'),1)


if __name__=='__main__':
    unittest.main()
