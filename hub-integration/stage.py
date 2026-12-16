"""Stage a pinned, digest-checked adapter and test it without production data."""
import argparse
import ast
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from urllib.request import urlopen

MANIFEST = {
    'hub_sso.py': '170842014c63ed77dbf58741ea7ef8e5a54129f659335e79ebacdf701e5805e3',
    'check_staged.py': '19fd174c3564f9aa6e16b5a7097db419de8101df77f90a361e1035c97028736d',
}


def prepare(label, files, info):
    originals = {}
    for name in ('backend/main.py', 'web/index.html', 'web/packing.html'):
        originals[name] = hashlib.sha256((label / name).read_bytes()).hexdigest()
    (label / '.source-version.json').write_text(json.dumps({
        'container': info['Id'], 'image': info['Image'],
        'runtime_user': info['Config'].get('User'), 'files': originals,
    }))
    main = label / 'backend/main.py'
    source = main.read_text()
    definitions = {node.name for node in ast.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    if not {'auth', 'clean_user', 'login', 'me'} <= definitions:
        raise RuntimeError('Unexpected label authentication structure')
    if 'from backend.hub_sso import install' in source:
        raise RuntimeError('The running application already has an SSO adapter; inspect before restaging')
    source += ('\n# HUB authentication adapter v1\n'
        'from backend.hub_sso import install as install_hub_sso\n'
        'install_hub_sso(app, globals())\n')
    compile(source, str(main), 'exec')
    for name in ('index.html', 'packing.html'):
        path = label / 'web' / name
        html = path.read_text()
        if '</title>' not in html:
            raise RuntimeError('Title marker missing: ' + name)
        path.write_text(html.replace('</title>', '</title><script src="/hub-sso.js"></script>', 1))
    main.write_text(source)
    (label / 'backend/hub_sso.py').write_bytes(files['hub_sso.py'])
    (label / 'check_staged.py').write_bytes(files['check_staged.py'])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--revision', required=True)
    revision = parser.parse_args().revision
    if not re.fullmatch('[a-f0-9]{40}', revision):
        raise RuntimeError('A full commit SHA is required')
    if os.geteuid() != 0:
        raise RuntimeError('Run with sudo')
    root = Path('/opt/label-flow')
    stage = Path((root / 'deploy/hub-sso-stage-path').read_text().strip()).resolve()
    if stage.parent != root / 'releases' or not (stage / '.sso-checked').is_file():
        raise RuntimeError('Verified HUB staging folder not found')

    files = {}
    for name, expected in MANIFEST.items():
        url = 'https://raw.githubusercontent.com/tjdghks4004-collab/Label_Develop/' + revision + '/hub-integration/' + name
        with urlopen(url, timeout=30) as response:
            content = response.read(262145)
        if len(content) > 262144 or hashlib.sha256(content).hexdigest() != expected:
            raise RuntimeError('Download checksum failed: ' + name)
        files[name] = content
        print('VERIFIED:', name, flush=True)

    ids = subprocess.check_output(['docker', 'compose', 'ps', '-q', 'app'], cwd=root, text=True).split()
    if len(ids) != 1:
        raise RuntimeError('Expected one label container')
    info = json.loads(subprocess.check_output(['docker', 'inspect', ids[0]], text=True))[0]
    label = stage / 'label'
    label.mkdir(exist_ok=True)
    (label / '.label-sso-checked').unlink(missing_ok=True)
    for folder in ('backend', 'web'):
        destination = label / folder
        destination.mkdir(exist_ok=True)
        subprocess.run(['docker', 'cp', ids[0] + ':/app/' + folder + '/.', str(destination)], check=True)
    prepare(label, files, info)

    subprocess.run([
        'docker', 'run', '--rm', '--network', 'none',
        '--user', '0:0', '--read-only',
        '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--memory', '384m', '--pids-limit', '128',
        '--tmpfs', '/tmp:rw,noexec,nosuid,size=64m',
        '--workdir', '/app',
        '-e', 'PYTHONDONTWRITEBYTECODE=1',
        '-e', 'LABEL_DATA_DIR=/tmp/label-sso-check',
        '-e', 'LABEL_SECURE_COOKIE=false',
        '--mount', 'type=bind,src=' + str(label / 'backend') + ',dst=/app/backend,readonly',
        '--mount', 'type=bind,src=' + str(label / 'web') + ',dst=/app/web,readonly',
        '--mount', 'type=bind,src=' + str(label / 'check_staged.py') + ',dst=/check_staged.py,readonly',
        '--entrypoint', 'python', info['Image'], '-c',
        "exec(compile(open('/check_staged.py').read(), '/check_staged.py', 'exec'))",
    ], check=True)
    (label / '.label-sso-checked').write_text('Staged checks passed\n')
    (root / 'deploy/label-sso-stage-path').write_text(str(label) + '\n')
    print('LABEL STAGE READY:', label)
    print('Production services and databases have NOT been changed.')


if __name__ == '__main__':
    main()
