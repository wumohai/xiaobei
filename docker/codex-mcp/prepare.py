"""Build a candidate against the verified sidecar release, never edit an active installation."""
import hashlib
import json
from pathlib import Path
import shutil
import sys

BASE = Path(__file__).resolve().parent
EXPECTED = {
    'oauth.mjs': '416824d68fc8cb81c67dd3d3ae166fd2f3569e58489ac6e92e6e4e1546805e54',
    'server.mjs': '5053371c64bb904b0e56417a8fee11232d6b53b3cb4ee1b2d19d8c7c7e13ab4b',
    'state.mjs': '3f6ba331d06f6d1f45ae8b80b1e7e0b10d4298fabf918385874ff8c896b2b629',
    'tools.mjs': 'e476c2830ceb50c524d9644969b3f82a3b3cb18f4518efecabfd5734fbc4f51b',
    'views.mjs': '527cc73708444439c7c7d6929f4c2201bca4ca5813362984d6559ce96cd86b39',
    'zh-CN.json': '0541d1f37b1aee8922ef868badc2ebff040fb2cb984857b813fd4f3a032d3553',
}


def replace(value, old, new):
    if value.count(old) != 1:
        raise ValueError('incompatible base: ' + old[:32])
    return value.replace(old, new)


def build(source, dest):
    files = {}
    for name, digest in EXPECTED.items():
        text = (source / name).read_text(encoding='utf-8')
        # The pinned deployment owns the administrator list. Never rewrite its roles.
        if hashlib.sha256(text.encode()).hexdigest() != digest:
            raise ValueError('incompatible release; review before upgrading: ' + name)
        files[name] = text

    state = replace(files['state.mjs'], 'export const one=', """
// Never grant a new business privilege to an existing OAuth connection.
if(!db.prepare('PRAGMA table_info(devices)').all().some(c=>c.name==='ops')){
  db.exec('ALTER TABLE devices ADD COLUMN ops INTEGER NOT NULL DEFAULT 0');
}
export const one=""")
    files['state.mjs'] = replace(state, 'device:d.id,canTask:',
        "device:d.id,personal:d.ops>=1,media:d.ops===2&&u.role==='admin',canTask:")
    auth = replace(files['oauth.mjs'], 'label,elevated,issued,seen,expires)', 'label,elevated,issued,seen,expires,ops)')
    auth = replace(auth, 'VALUES(?,?,?,?,?,?,?,?,?)', 'VALUES(?,?,?,?,?,?,?,?,?,?)')
    auth = replace(auth, "Number(u.role!=='member'),now(),now(),expires);",
                   "Number(u.role!=='member'),now(),now(),expires,t.ops);")
    auth = replace(auth, "issue('code',{...t,label},90)", "issue('code',{...t,label,ops:Number(selected)},90)")
    files['oauth.mjs'] = replace(auth, "      target.searchParams.set('code',", """
      const selected=req.body.operations ?? '0';
      if(!['0','1','2'].includes(selected) || (selected==='2' && u.role!=='admin'))
        return res.status(403).send(notice(tr.denied));
      target.searchParams.set('code',""")
    tools = "import {registerOperations} from './operations.mjs';\n" + files['tools.mjs']
    tools = replace(tools, "version:'1.0.0'", "version:'2.0.0'")
    tools = replace(tools, 'role:u.role,', 'role:u.role,personal:u.personal,media:u.media,')
    files['tools.mjs'] = replace(tools, '  return server;', '  registerOperations(server,()=>lookup(access));\n  return server;')
    labels = json.loads(files['zh-CN.json'])
    labels.update(json.loads((BASE/'operations.zh-CN.json').read_text(encoding='utf-8')))
    files['zh-CN.json'] = json.dumps(labels, ensure_ascii=False, indent=2)+'\n'
    files['server.mjs'] = replace(files['server.mjs'], "express.json({limit:'16kb',inflate:false})",
                                  "express.json({limit:'256kb',inflate:false})")
    for name in ('views.mjs', 'views.css'):
        files[name] = (BASE/name).read_text(encoding='utf-8')
    dest.mkdir(mode=0o700,parents=True,exist_ok=False)
    for name, text in files.items():
        (dest/name).write_text(text, encoding='utf-8', newline='\n')
    shutil.copyfile(BASE/'operations.mjs',dest/'operations.mjs')


if __name__ == '__main__':
    build(Path(sys.argv[1]), Path(sys.argv[2]))
