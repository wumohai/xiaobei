"""Private, single-worker adapter. No generic command, request, URL, path or secret inputs."""
import base64
import hashlib
import json
import os
import re
import selectors
import socket
import socketserver
import stat
import struct
import sys
import subprocess
import tempfile
import time
import uuid
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlsplit

STATE = Path('/root/.openclaw')
WORK = STATE / 'workspace-main'
SOCKET = Path('/run/xb-ops/ops.sock')
BIN = STATE / 'bin'
COMMANDS = {'wechat': 'wx-mp-engagement', 'channels': 'wx-channel-engagement', 'xhs': 'xhs-engagement'}
LISTS = {'wechat': 'articles', 'channels': 'posts', 'xhs': 'notes'}
LOGIN = {'wechat': 'wx-mp-engagement', 'channels': 'wechat-channels-publish', 'xhs': 'xhs-publish'}
READS = {'accounts', 'read', 'search', 'receipts', 'status'}
WRITES = {'save', 'submit', 'upload', 'cancel', 'draft_submit'}
METRICS = {'reads', 'plays', 'likes', 'favorites', 'comments', 'shares', 'views',
           'impressions', 'collects', 'exposure', 'interactions', 'clicks', 'watch_time'}
SAFE_ERRORS = {'FORBIDDEN', 'INVALID_INPUT', 'NOT_FOUND', 'CONFLICT', 'UNAUTHORIZED',
               'UNAVAILABLE', 'DUPLICATE', 'CONFIRMATION_REQUIRED', 'PAST_SCHEDULE'}


class Problem(Exception):
    pass


def require(condition, code='invalid_input'):
    if not condition:
        raise Problem(code)


def object_file(path):
    if not path.exists():
        return {}
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 65536, 'config_invalid')
    data = json.loads(path.read_text(encoding='utf-8'))
    require(isinstance(data, dict), 'config_invalid')
    return data


def temporary_id():
    return str(uuid.uuid4())


def command(name, *args, env=None, wait=42, write=False):
    """Fixed executables and argument vectors only. Never return stdout/stderr verbatim."""
    require(name in {*COMMANDS.values(), *LOGIN.values(), 'publish-center', 'wx-mp-publisher'})
    try:
        p = subprocess.run([str(BIN/name), *args], cwd=WORK, env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=wait, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise Problem('outcome_unknown' if write else 'tool_unavailable') from None
    if p.returncode:
        if name == 'publish-center':
            try:
                code = json.loads(p.stderr)['error']['code']
                if code in SAFE_ERRORS and code != 'UNAVAILABLE':
                    raise Problem(code)
            except (ValueError, KeyError, TypeError):
                pass
        if p.returncode == 2 and 'login-confirm' in args:
            raise Problem('login_not_confirmed')
        if p.returncode == 2 and ('check' in args or 'list' in args):
            raise Problem('login_required_or_unverified')
        raise Problem('outcome_unknown' if write else 'tool_failed')
    try:
        data = json.loads(p.stdout.splitlines()[-1] if name == 'wx-mp-publisher' else p.stdout)
    except (ValueError, IndexError):
        raise Problem('outcome_unknown' if write else 'invalid_response') from None
    require(isinstance(data, (dict, list)), 'outcome_unknown' if write else 'invalid_response')
    return data


def crop_qr(path, platform):
    # The WeChat tools can produce whole screenshots. Only return a verified code region.
    import cv2
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= 5_000_000, 'qr_unavailable')
    image = cv2.imread(str(path))
    require(image is not None, 'qr_unavailable')
    value, points, _ = cv2.QRCodeDetector().detectAndDecode(image)
    require(value and points is not None, 'qr_not_verified')
    url = urlsplit(value)
    if platform == 'channels':
        require(url.scheme == 'https' and url.netloc == 'open.weixin.qq.com' and url.path.startswith('/connect/'), 'qr_not_verified')
    elif platform == 'wechat':
        require(url.netloc in {'mp.weixin.qq.com','weixin.qq.com','open.weixin.qq.com','login.weixin.qq.com'},
                'qr_not_verified')
    else:
        require(url.netloc == 'xiaohongshu.com' or url.netloc.endswith('.xiaohongshu.com')
                or url.netloc == 'xhslink.com', 'qr_not_verified')
    require(url.scheme in ('http','https'), 'qr_not_verified')
    x, y, w, h = cv2.boundingRect(points)
    require(w > 48 and h > 48, 'qr_not_verified')
    pad = max(w,h)//7
    cropped = image[max(0,y-3):y+h+3,max(0,x-3):x+w+3]
    cropped = cv2.copyMakeBorder(cropped,pad,pad,pad,pad,cv2.BORDER_CONSTANT,value=(255,255,255))
    ok, raw = cv2.imencode('.png',cropped)
    require(ok and len(raw)<=512000, 'qr_not_verified')
    return base64.b64encode(raw).decode('ascii')


def stop_process(child):
    if child and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=6)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
    if child and child.stdout:
        child.stdout.close()


def start_creator(directory):
    # Creator keeps its own login process alive through the user's scan.
    env = dict(os.environ, XHS_CREATOR_QR_IMAGE=str(directory/'creator.png'))
    child = subprocess.Popen([str(BIN/'xhs-publish'), 'login'], cwd=WORK, env=env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(child.stdout, selectors.EVENT_READ)
            require(selector.select(timeout=39), 'qr_not_ready')
        obj = json.loads(child.stdout.readline(8192))
        require(obj.get('ok') and obj.get('state')=='awaiting_scan', 'qr_not_ready')
        return child, obj
    except Exception:
        stop_process(child)
        raise Problem('qr_not_ready') from None


def normalize_metrics(platform, result, limit):
    rows = result.get(LISTS[platform])
    require(result.get('ok') is True and isinstance(rows,list), 'metrics_unavailable')
    items = []
    for row in rows[:limit]:
        metrics = row.get('metrics',row)
        values = {k:v for k,v in metrics.items() if k in METRICS and
                  (type(v) in (int,float) or (isinstance(v,str) and re.fullmatch(r'[\d.,]+[万亿%]?',v)))}
        items.append({'title':str(row.get('title') or row.get('desc') or '')[:600],
                      'publishedAt':row.get('published_at') or row.get('date'), 'metrics':values})
    return {'platform':platform, 'observed':len(rows), 'items':items}


def safe_center(data):
    if isinstance(data, list):
        return [safe_center(v) for v in data]
    if isinstance(data, dict):
        return {k:safe_center(v) for k,v in data.items() if not re.search(
            r'confirmation|authorization|apikey|api_key|secret|password|token|cookie|file_path|idempotency',k,re.I)}
    return data


class Operations:
    def __init__(self, state=STATE, clock=time.monotonic, invoke=command, qr=crop_qr):
        self.home = state
        self.clock = clock
        self.invoke = invoke
        self.qr = qr
        self.login = None
        self.refresh_owner = None
        self.assets = {}
        self.previews = {}
        self.private = state/'codex-operations'
        self.private.mkdir(mode=0o700,parents=True,exist_ok=True)

    def finish_login(self):
        login,self.login = self.login,None
        if login:
            stop_process(login.get('child'))
            login['tmp'].cleanup()

    def sweep(self):
        if self.login and self.login['until']<=self.clock():
            if self.login['platform']=='channels':
                self.refresh_owner=self.login['owner']
            self.finish_login()
        for store in [self.assets,self.previews]:
            for k,obj in list(store.items()):
                if obj['until']<=self.clock():
                    del store[k]

    def accounts(self):
        rows = object_file(self.home/'wx-mp-publisher'/'accounts.json').get('accounts',[])
        accounts = {}
        for row in rows:
            alias = row.get('alias')
            if alias and row.get('appId') and row.get('appSecret'):
                require(alias not in accounts, 'config_invalid')
                accounts[alias] = row['appId']
        return accounts

    def media(self, op, who, args):
        platform = args['platform']
        require(platform in LOGIN)
        if platform=='xhs':
            require(os.getenv('OFB_KEY','').strip(),'relay_not_configured')
        if op=='media_confirm':
            job=self.login
            require(job and (job['owner'],job['platform'],job['id'])==(who,platform,args['ticket']),
                    'ticket_expired')
            result=self.invoke(LOGIN[platform],'login-confirm')
            require(result.get('ok') is True,'login_not_confirmed')
            self.finish_login()
            return {'platform':platform,'state':'authenticated'}
        require(not self.login,'login_in_progress')
        if op in {'media_posts','media_check'}:
            if platform=='xhs' and op=='media_check':
                data=self.invoke('xhs-publish','check')
            else:
                data=self.invoke(COMMANDS[platform],'list')
            require(data.get('ok') is True,'login_unverified')
            if op=='media_check':
                return {'platform':platform,'state':'authenticated'}
            limit=args['limit']
            require(type(limit) is int and 1<=limit<=50)
            return normalize_metrics(platform,data,limit)
        require(op=='media_login')
        require(args.get('confirmed') is True,'confirmation_required')
        temp=tempfile.TemporaryDirectory()
        directory=Path(temp.name)
        job={'id':temporary_id(),'owner':who,'tmp':temp,'platform':platform,'until':self.clock()+210}
        self.login=job
        try:
            if platform=='xhs':
                job['child'],data=start_creator(directory)
            else:
                refresh=['--refresh'] if platform=='channels' and self.refresh_owner==who else []
                data=self.invoke(LOGIN[platform],'login',*refresh,env=dict(os.environ,WX_CHANNEL_QR_DIR=temp.name))
                if platform=='channels':
                    self.refresh_owner=None
            require(data.get('ok') is True,'qr_unavailable')
            if data.get('already_logged_in') is True:
                self.finish_login()
                return {'platform':platform,'state':'authenticated'}
            require(platform!='channels' or data.get('qr_verified') is True,'qr_not_verified')
            path=Path(data['qr_path'])
            if platform=='wechat':
                require(path==Path('/tmp/qr-wx-mp.png'),'qr_unavailable')
            else:
                require(path.parent==directory and path.suffix=='.png','qr_unavailable')
            try:
                png=self.qr(path,platform)
            finally:
                if platform!='xhs':
                    path.unlink(missing_ok=True)
            job['until']=self.clock()+210
            return {'platform':platform,'state':'awaiting_scan','ticket':job['id'],'png':png}
        except Exception:
            self.finish_login()
            raise

    def asset_part(self, who, args):
        key=(who,args['uploadId'])
        part=args['data']
        i=args['index']
        require(0<=i<160 and 4<=len(part)<=10000 and len(part)%4==0)
        if key not in self.assets:
            require(i==0,'part_order')
            require(len(self.assets)<12 and sum(k[0]==who for k in self.assets)<5,'upload_limit')
            self.assets[key]={'until':self.clock()+900,'parts':[]}
        item=self.assets[key]
        parts=item['parts']
        if i<len(parts):
            require(parts[i]==part and args['final']==('image' in item and i==len(parts)-1),'part_conflict')
        else:
            require(i==len(parts) and 'image' not in item and (args['final'] or '=' not in part),'part_order')
            require(sum(map(len,parts))+len(part)<=1398104,'image_too_large')
            parts.append(part)
        if not args['final']:
            return {'next':len(parts)}
        if 'image' not in item:
            try:
                raw=base64.b64decode(''.join(parts),validate=True)
                require(len(raw)<=1048576,'image_too_large')
                suffix='png' if raw.startswith(b'\x89PNG\r\n\x1a\n') else 'jpg' if raw.startswith(b'\xff\xd8\xff') else 'webp' if raw.startswith(b'RIFF') and raw[8:12]==b'WEBP' else ''
                require(suffix,'unsupported_image')
                import io
                from PIL import Image
                with Image.open(io.BytesIO(raw)) as im:
                    require(im.width*im.height<=24000000 and im.format in {'PNG','JPEG','WEBP'},'invalid_image')
                    im.verify()
                item.update(image=raw,suffix=suffix,assetId=temporary_id())
            except Exception:
                del self.assets[key]
                raise Problem('invalid_image') from None
        return {'assetId':item['assetId'],'bytes':len(item['image'])}

    def asset(self,who,asset_id):
        item=next((v for k,v in self.assets.items() if k[0]==who and v.get('assetId')==asset_id),None)
        require(item and asset_id,'asset_expired')
        return item

    def preview(self,who,op,params):
        require(len(self.previews)<80,'preview_limit')
        key=temporary_id()
        self.previews[key]={'owner':who,'op':op,'params':params,'until':self.clock()+600}
        return key

    def take(self,who,op,args):
        key=args['previewId']
        p=self.previews.get(key)
        require(p and p['owner']==who and p['op']==op,'preview_expired')
        del self.previews[key]
        return p['params']

    def draft(self,who,args):
        require(os.getenv('OFB_KEY','').strip(),'relay_not_configured')
        alias=args['alias']
        accounts=self.accounts()
        require(isinstance(alias,str) and alias in accounts and not alias.startswith('-'),'account_not_configured')
        # Construct frontmatter ourselves. Do not allow arbitrary local or remote image references.
        require(not re.search(r'!|<|>|[\x00]',args['body']) and not re.search(r'[\r\n\x00]',args['title']),
                'text_only')
        img=self.asset(who,args['assetId'])
        require(img['suffix'] in {'png','jpg'},'cover_format')
        cover='cover.'+img['suffix']
        md='---\ntitle: '+json.dumps(args['title'],ensure_ascii=False)+'\ncover: '+cover+'\n---\n'+args['body']
        return accounts[alias],alias,cover,img['image'],md

    def native_draft(self,op,who,args):
        if op=='draft_prepare':
            app_id,*_=self.draft(who,args)
            preview=self.preview(who,'draft_submit',{'account':app_id,'args':dict(args)})
            return {'action':'draft','previewId':preview,**args}
        params=self.take(who,op,args)
        app_id,alias,cover,image,md=self.draft(who,params['args'])
        require(app_id==params['account'],'configuration_changed')
        with tempfile.TemporaryDirectory() as d:
            (Path(d)/cover).write_bytes(image)
            file=Path(d)/'draft.md'
            file.write_text(md,encoding='utf-8')
            result=self.invoke('wx-mp-publisher',str(file),'--account',alias,'--native',write=True)
        require(result.get('draft_created') is True and result.get('published') is False and
                result.get('media_id') and result.get('account')==alias,'outcome_unknown')
        return {'account':alias,'draft_created':True,'published':False}

    def center(self,op,who,args,cfg):
        url,key=cfg.get('url'),cfg.get('apiKey')
        require(url and key,'personal_center_not_configured')
        identity=hashlib.sha256((url+'\n'+key).encode()).hexdigest()
        state=self.private/'receipts'/who[0]/identity
        env={k:v for k,v in os.environ.items() if not k.startswith('PUBLISH_CENTER_') and k!='OFB_KEY'}
        env.update(PUBLISH_CENTER_URL=url,PUBLISH_CENTER_API_KEY=key,PUBLISH_CENTER_STATE_DIR=str(state),
                   PUBLISH_CENTER_TIMEOUT_SECONDS='22')
        def call(*argv):
            return self.invoke('publish-center',op,*argv,env=env,write=op in WRITES)
        if op=='submit':
            prepared=self.take(who,op,args)
            require(prepared['identity']==identity,'configuration_changed')
            file=state/'confirmations'/(prepared['id']+'.json')
            require(file.is_file() and not file.is_symlink() and
                    hashlib.sha256(file.read_bytes()).digest()==prepared['digest'],'preview_changed')
            result=call('--confirmation-id',prepared['id'])
        elif op=='upload':
            img=self.asset(who,args['assetId'])
            with tempfile.TemporaryDirectory() as d:
                f=Path(d)/('image.'+img['suffix'])
                f.write_bytes(img['image'])
                result=call('--space','company','--file',str(f))
        else:
            space=args['space']
            require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:@+-]{0,199}',space))
            argv=['--space',space]
            if op in ('read','search','status','cancel'):
                field={'read':'version','search':'query','status':'target','cancel':'target'}[op]
                argv.append('--'+field+'='+args[field])
            if op in ('prepare','save'):
                body=args['targets' if op=='prepare' else 'article']
                if op=='save' and 'previous' in args:
                    argv.append('--previous='+args['previous'])
                with tempfile.TemporaryDirectory() as d:
                    f=Path(d)/'payload.json'
                    f.write_text(json.dumps(body,ensure_ascii=False),encoding='utf-8')
                    result=call(*argv,'--targets' if op=='prepare' else '--file',str(f))
                if op=='prepare':
                    cid=result.get('confirmationId')
                    if cid:
                        require(result.get('mode') in ('live','simulation') and len(result.get('targets',[]))==len(body)
                                and all(not row.get('issues') for row in result['targets']),'preflight_failed')
                        require(isinstance(cid,str) and re.fullmatch('[a-f0-9]{24}',cid),'preflight_failed')
                        file=state/'confirmations'/(cid+'.json')
                        require(file.is_file() and not file.is_symlink(),'preflight_failed')
                        digest=hashlib.sha256(file.read_bytes()).digest()
                        result['previewId']=self.preview(who,'submit',{'id':cid,'identity':identity,'digest':digest})
            else:
                result=call(*argv)
        return {'result':safe_center(result)} if isinstance(result,list) else safe_center(result)

    def handle(self,op,payload):
        self.sweep()
        user, device, args=payload['user'],payload['device'],payload['args']
        require(re.fullmatch('[a-z][a-z0-9_-]{2,30}',user) and re.fullmatch('[a-f0-9]{64}',device))
        who=(user,device)
        require(isinstance(args,dict))
        if op in WRITES:
            require(args.get('confirmed') is True,'confirmation_required')
        admin=payload.get('admin') is True
        cfg={} if op.startswith(('media_', 'draft_')) or op=='upload_part' else object_file(self.private/'users'/(user+'.json'))
        if op=='capabilities':
            result={'centerConfigured':bool(cfg.get('url') and cfg.get('apiKey'))}
            if admin:
                relay=bool(os.getenv('OFB_KEY','').strip())
                result.update(wechatDraftAliases=list(self.accounts()),relayConfigured=relay,
                              mediaPlatforms={k:('needs_relay' if k=='xhs' and not relay else 'unchecked')
                                              for k in LOGIN})
            return result
        if op in ('media_login','media_confirm','media_check','media_posts'):
            require(admin,'admin_required')
            return self.media(op,who,args)
        if op=='upload_part':
            return self.asset_part(who,args)
        if op in ('draft_prepare','draft_submit'):
            require(admin,'admin_required')
            return self.native_draft(op,who,args)
        require(op in READS|{'prepare','submit','save','upload','cancel'},'unsupported')
        return self.center(op,who,args,cfg)


def dispatch(ops,op,payload):
    # Both processes share the host clock. Discard delayed deliveries, including
    # requests left in the socket backlog after an adapter/client restart.
    sent=payload.get('sentAt')
    require(type(sent) is int and 0 <= time.time_ns()//1_000_000-sent <= 4000, 'request_expired')
    return ops.handle(op,payload)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def check_peer(self):
        _,uid,_=struct.unpack('3i',self.connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))
        require(uid==65532,'denied')

    def do_POST(self):
        op=self.path[1:]
        try:
            self.check_peer()
            length=int(self.headers.get('Content-Length','0'))
            require(0<length<=262144)
            result=dispatch(self.server.ops,op,json.loads(self.rfile.read(length)))
            body=json.dumps(result,ensure_ascii=False,allow_nan=False).encode()
            require(len(body)<=1500000,'result_too_large')
        except Problem as exc:
            body=json.dumps({'error':str(exc)}).encode()
        except Exception:
            body=json.dumps({'error':'outcome_unknown' if op in WRITES else 'operation_failed'}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(getattr(socketserver,'UnixStreamServer',socketserver.BaseServer)):
    def get_request(self):
        conn,address=super().get_request()
        conn.settimeout(4)
        return conn,address

    def service_actions(self):
        self.ops.sweep()


if __name__=='__main__':
    require(sys.platform=='linux','linux_required')
    os.umask(0o077)
    if SOCKET.exists():
        require(stat.S_ISSOCK(SOCKET.lstat().st_mode))
        SOCKET.unlink()
    with Server(str(SOCKET),Handler) as server:
        server.ops=Operations()
        # The main container intentionally has no CAP_CHOWN. A setgid bind
        # directory assigns the MCP group at creation, before access is opened.
        node=SOCKET.lstat()
        require((node.st_uid,node.st_gid)==(0,65532),'invalid_socket_group')
        SOCKET.chmod(0o660)
        server.serve_forever(2)
