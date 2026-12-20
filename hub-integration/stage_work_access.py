"""Prepare and test master-controlled native menu administration without switching services."""
import argparse
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from urllib.request import urlopen

MANIFEST = {'work_access_bundle.json': '669d03b918601f2e038ef288a94ba011f2daa74c5bf8e6e74f18653129152e76', 'hub_admin.py': 'c067f4da35f871c7ac334c8b00081f6ee5a88005f54a9bc08e09f656c099eced', 'check_staged.py': '19fd174c3564f9aa6e16b5a7097db419de8101df77f90a361e1035c97028736d', 'check_work_access.py': '0bdcd13dfbcfcb4c24b6b40ef662eb3d104c4a6eee0e9f80ea3211451d85a21c'}


def run(command, cwd=None):
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True)
    if result.returncode:
        # Stage checks use only synthetic accounts and synthetic secrets.
        if result.stdout:
            print(result.stdout[-12000:], flush=True)
        if result.stderr:
            print(result.stderr[-12000:], flush=True)
        raise RuntimeError('Stage command failed: ' + ' '.join(command[:2]))
    return result.stdout


def one_id(command):
    ids = run(command).split()
    if len(ids) != 1:
        raise RuntimeError('Expected exactly one application container')
    return ids[0]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def render(root, bundle):
    originals = {}
    for name, changes in bundle['patches'].items():
        path = root / name
        source = path.read_text()
        originals[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        for change in changes:
            if source.count(change['before']) != 1:
                raise RuntimeError('Unsupported source version: ' + name + '; no running files changed')
            source = source.replace(change['before'], change['after'], 1)
        path.write_text(source)
    for name, source in bundle['new'].items():
        path = root / name
        if path.exists():
            raise RuntimeError('New file already exists: ' + name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    return originals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--expected-host', required=True)
    parser.add_argument('--root', type=Path, default=Path('/opt/label-flow'))
    args = parser.parse_args()
    if os.geteuid() != 0 or socket.gethostname() != args.expected_host:
        raise SystemExit('STOP: Run as root on the expected HUB/label server.')
    if not re.fullmatch('[a-f0-9]{40}', args.revision):
        raise SystemExit('A full pinned revision is required.')
    root = args.root.resolve()
    downloads = {}
    for name, expected in MANIFEST.items():
        url = 'https://raw.githubusercontent.com/tjdghks4004-collab/Label_Develop/' + args.revision + '/hub-integration/' + name
        with urlopen(url, timeout=30) as response:
            data = response.read(1048577)
        if len(data) > 1048576 or hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError('Download verification failed: ' + name)
        downloads[name] = data
    hub = one_id(['docker', 'ps', '-q', '--filter', 'label=com.scm.work-hub=app'])
    label = one_id(['docker', 'compose', '-f', str(root / 'compose.yaml'), 'ps', '-q', 'app'])
    hub_info = json.loads(run(['docker', 'inspect', hub]))[0]
    label_info = json.loads(run(['docker', 'inspect', label]))[0]
    mounts = [m for m in hub_info['Mounts'] if m['Destination'] == '/hub-sso']
    if len(mounts) != 1:
        raise RuntimeError('Expected one HUB source directory mount')
    hub_source = Path(mounts[0]['Source'])
    stage = Path(tempfile.mkdtemp(prefix='work-access-', dir=root / 'releases'))
    os.chmod(stage, 0o700)
    candidate = stage / 'hub'
    candidate.mkdir()
    for name in ('server.mjs', 'store.mjs', 'account-policy.mjs'):
        shutil.copy2(hub_source / name, candidate / name)
    for path in (hub_source / 'public').rglob('*'):
        if path.is_file() and not path.is_symlink() and path.suffix in ('.mjs', '.js', '.css', '.html'):
            target = candidate / path.relative_to(hub_source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    versions = render(candidate, json.loads(downloads['work_access_bundle.json']))
    label_candidate = stage / 'label'
    label_candidate.mkdir()
    for folder in ('backend', 'web'):
        destination = label_candidate / folder
        destination.mkdir()
        run(['docker', 'cp', label + ':/app/' + folder + '/.', str(destination)])
    main_path = label_candidate / 'backend/main.py'
    original_main = main_path.read_bytes()
    source = original_main.decode()
    anchor = 'install_hub_sso(app, globals())'
    if source.count(anchor) != 1 or 'install_hub_admin' in source:
        raise RuntimeError('Unexpected SSO installation structure')
    source = source.replace(anchor, 'from backend.hub_admin import install as install_hub_admin\ninstall_hub_admin(app, install_hub_sso(app, globals()))')
    compile(source, str(main_path), 'exec')
    main_path.write_text(source)
    (label_candidate / 'backend/hub_admin.py').write_bytes(downloads['hub_admin.py'])
    for name in ('check_staged.py', 'check_work_access.py'):
        (stage / name).write_bytes(downloads[name])
    run(['docker', 'run', '--rm', '--network', 'none', '--user', '0:0', '--read-only',
         '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '384m', '--pids-limit', '128',
         '--tmpfs', '/tmp:rw,noexec,nosuid,size=64m', '--workdir', '/candidate',
         '--mount', 'type=bind,src=' + str(candidate) + ',dst=/candidate,readonly',
         '--entrypoint', 'node', hub_info['Image'], '--test', '/candidate/test/service-admin.test.mjs'])
    print('PASS: staged HUB master-proof, replay, logout/demotion and CSRF checks', flush=True)
    output = run(['docker', 'run', '--rm', '--network', 'none', '--user', '0:0', '--read-only',
         '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges', '--memory', '384m', '--pids-limit', '128',
         '--tmpfs', '/tmp:rw,noexec,nosuid,size=64m', '--workdir', '/app',
         '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'LABEL_DATA_DIR=/tmp/work-access-check',
         '-e', 'LABEL_SECURE_COOKIE=false',
         '--mount', 'type=bind,src=' + str(label_candidate / 'backend') + ',dst=/app/backend,readonly',
         '--mount', 'type=bind,src=' + str(label_candidate / 'web') + ',dst=/app/web,readonly',
         '--mount', 'type=bind,src=' + str(stage / 'check_staged.py') + ',dst=/check_staged.py,readonly',
         '--mount', 'type=bind,src=' + str(stage / 'check_work_access.py') + ',dst=/check_work_access.py,readonly',
         '--entrypoint', 'python', label_info['Image'], '-c',
         "exec(compile(open('/check_work_access.py').read(), '/check_work_access.py', 'exec'))"])
    print(output.strip(), flush=True)
    metadata = {'hubId': hub_info['Id'], 'labelId': label_info['Id'],
                'hubSource': str(hub_source), 'hubVersions': versions,
                'labelMainVersion': hashlib.sha256(original_main).hexdigest(),
                'candidateVersions': {str(p.relative_to(stage)): digest(p) for p in stage.rglob('*') if p.is_file() and p.suffix in ('.mjs', '.py', '.html', '.css')}}
    (stage / 'checked.json').write_text(json.dumps(metadata, indent=2))
    (root / 'deploy/work-access-stage-path').write_text(str(stage) + '\n')
    print('WORK ACCESS STAGE READY:', stage)
    print('Running services, account permissions, secrets and production databases have NOT been changed.')


if __name__ == '__main__':
    main()
