"""Create a reviewable overlay only. Does not install, restart, or touch state."""
import hashlib
import os
from pathlib import Path
import shutil
import sys

from prepare import BASE, build, replace

PINNED = {
    'compose.yaml': '5609b871a6563c30afd8017c5dd046d4658ae762abdd3969ba6649863ed15118',
    'edge/compose.yaml': 'fe6f25b4c9082ac09229f413941001ef614ad253cc850c99e4fd1f725b29eeeb',
    'edge/proxy/routes.caddy': '496736272b40949da283c3f70af31ffe8c6b64ce8f4c71513c038e950720cb9c',
    'xb-work/start.sh': '911f0fc78c8b148ee73210f710dbe58fa11298ed1edba037fc317f1a73e02f33',
}


def configure(files):
    main = '      - ./edge/relay:/run/relay\n'
    edge = '    - ./mcp-state:/data\n    - ./relay:/run/relay:ro\n'
    files['compose.yaml'] = replace(files['compose.yaml'], main,
                                     main + '      - ./edge/ops-socket:/run/xb-ops\n')
    files['edge/compose.yaml'] = replace(files['edge/compose.yaml'], edge,
                                          edge + '    - ./ops-socket:/run/xb-ops:ro\n')
    script = replace(files['xb-work/start.sh'], 'relay=$!\n',
                     'relay=$!\npython3 -B /opt/xb-work/bridge.py &\nops=$!\n')
    children = '"$gateway" "$relay" "$member"'
    for prefix in ('kill -TERM ', 'wait -n '):
        script = replace(script, prefix+children, prefix+children+' "$ops"')
    files['xb-work/start.sh'] = script

    # Keep OAuth endpoints at their previous limit, even though the old route
    # handled both OAuth and MCP. Duplicate only the existing proxy stanza.
    routes = files['edge/proxy/routes.caddy']
    start = routes.index('@mcpApi path /mcp ')
    end = routes.index('@mcpBrowser path', start)
    old = routes[start:end]
    tail = old.split('handle @mcpApi {', 1)[1]
    mcp = 'handle /mcp {' + replace(tail, 'max_size 16KB', 'max_size 256KiB')
    oauth = replace(old, '@mcpApi path /mcp ', '@mcpApi path ')
    files['edge/proxy/routes.caddy'] = replace(routes, old, mcp + oauth)


def stage(source, dest):
    if dest.exists() or dest.resolve().is_relative_to(source.resolve()):
        raise ValueError('use a new directory outside the installation')
    files = {}
    for name, digest in PINNED.items():
        data = (source/name).read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError('unexpected release, review required: ' + name)
        files[name] = data.decode('utf-8')
    configure(files)
    dest.mkdir(mode=0o700)
    app = Path('edge/codex-mcp/app')
    build(source/app, dest/app)
    (dest/app).chmod(0o755)
    for path in (dest/app).iterdir():
        path.chmod(0o644)
    for name, value in files.items():
        path = dest/name
        path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        path.write_text(value, encoding='utf-8', newline='\n')
        path.chmod(0o700 if name.endswith('.sh') else 0o600)
    shutil.copyfile(BASE/'bridge.py', dest/'xb-work/bridge.py')
    (dest/'xb-work/bridge.py').chmod(0o600)


if __name__ == '__main__':
    os.umask(0o077)
    stage(Path(sys.argv[1]), Path(sys.argv[2]))
