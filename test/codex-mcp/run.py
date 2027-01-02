"""Supply original sidecar kit and a directory with node_modules from the pinned OpenClaw installation."""
from http.server import HTTPServer
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'docker/codex-mcp'))
from prepare import build,replace
from test_bridge import AdapterLab, MockCenter, respond, bridge

kit=Path(sys.argv[1]).resolve()
parent=Path(sys.argv[2]).resolve()
out=Path(tempfile.mkdtemp(prefix='xb-ops-lab-',dir=parent))/'app'
build(kit,out)
print('LAB',out,flush=True)
state=out/'state.mjs'
text=replace(state.read_text(encoding='utf-8'),"'/data/xiaobei.sqlite'","':memory:'")
text=replace(text,"'/users/users.yml'","'test-users.json'")
# Replace the two deployment names only in the isolated test copy.
admins=json.loads(re.search(r'const role=(\[.*?\])\.includes\(name\)',text).group(1))
owner,operator=admins
text=replace(text,f'users.{owner}?.password','users.owner?.password')
text=replace(text,json.dumps(admins)+'.includes(name)','["owner", "operator"].includes(name)')
state.write_text(text,encoding='utf-8')
(out/'test-users.json').write_text('{"users":{"owner":{"password":"dummy1","groups":["xb"]},"operator":{"password":"dummy2","groups":["xb","xb-task"]},"member":{"password":"dummy3","groups":["xb"]}}}')
shutil.copyfile(Path(__file__).with_name('smoke.mjs'),out/'smoke.mjs')
class LocalHandler(bridge.Handler):
    def check_peer(self):
        # Windows does not provide SO_PEERCRED. The ephemeral listener only
        # serves disposable fixtures, never the main container or its tools.
        bridge.require(self.client_address[0]=='127.0.0.1')


with tempfile.TemporaryDirectory() as work, MockCenter(respond) as center, HTTPServer(('127.0.0.1',0),LocalHandler) as server:
    lab=AdapterLab(Path(work),center)
    lab.config('operator')
    server.ops=lab.ops
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        # Keep the HTTP framing, timeout, dispatch and size limits of the real adapter.
        operations=out/'operations.mjs'
        source=replace(operations.read_text(encoding='utf-8'),"socketPath:path,method:'POST'",
                       f"host:'127.0.0.1',port:{server.server_port},method:'POST'")
        operations.write_text(source,encoding='utf-8')
        subprocess.run([sys.argv[3] if len(sys.argv)>3 else 'node','--no-warnings','smoke.mjs'],
                       check=True,cwd=out,env=dict(os.environ,XB_ORIGIN='https://xiaobei.test:19443'),timeout=75)
        assert [c['path'].rsplit('/',1)[1] for c in center.calls]==['accounts','prepare','submit','status']
        print('PASS OAuth identity -> MCP SDK -> HTTP adapter -> publish-center CLI -> isolated fixture')
    finally:
        server.shutdown()
        thread.join(timeout=5)
