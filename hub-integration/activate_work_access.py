"""Activate a verified native-menu administration stage with online backups and rollback."""
import argparse
import copy
import hashlib
import http.cookiejar
import importlib.util
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import tempfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener

# Keep deployment artifacts private; this module never prints configuration,
# credentials, account lists or HTTP response bodies from production.
POINTERS = ('deploy/hub-sso-active.json', 'deploy/hub-sso-stage-path',
            'deploy/label-sso-stage-path', 'deploy/work-access-active.json')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def helper_module(path):
    spec = importlib.util.spec_from_file_location('sso_activation', path)
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    for name in ('Engine', 'spec_for', 'replace', 'restore', 'wait_health', 'save_compose',
                 'compose_candidate', 'normalize_compose', 'check_sso', 'hub_tool', 'label_tool'):
        if not hasattr(h, name):
            raise RuntimeError('Unsupported activation helper: ' + name)
    return h


def backup_pointers(root, recovery):
    result = {}
    for name in POINTERS:
        path = root / name
        result[name] = path.is_file()
        if path.is_file():
            target = recovery / 'pointers' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
    return result


def restore_pointers(root, recovery, pointers):
    for name, existed in pointers.items():
        if existed:
            shutil.copy2(recovery / 'pointers' / name, root / name)
        else:
            (root / name).unlink(missing_ok=True)


def restore(h, recovery, state):
    h.restore(h.Engine(), state, recovery)
    restore_pointers(h.ROOT, recovery, state['pointers'])
    h.save(recovery / 'state.json', state)


def verify_stage(h, root, stage, hub, label):
    if stage.parent != root / 'releases' or not stage.name.startswith('work-access-'):
        raise RuntimeError('Unexpected candidate path')
    metadata = json.loads((stage / 'checked.json').read_text())
    if metadata['hubId'] != hub['Id'] or metadata['labelId'] != label['Id']:
        raise RuntimeError('A running container changed after staging; restage first')
    source = Path(metadata['hubSource'])
    mounts = [m for m in hub['Mounts'] if m['Destination'] == '/hub-sso']
    if len(mounts) != 1 or Path(mounts[0]['Source']) != source:
        raise RuntimeError('The HUB source mount changed after staging')
    for name, expected in metadata['hubVersions'].items():
        if digest(source / name) != expected:
            raise RuntimeError('Live HUB source changed after staging: ' + name)
    raw = h.run(['docker', 'exec', label['Id'], 'python', '-c',
                 "import hashlib;from pathlib import Path;print(hashlib.sha256(Path('/app/backend/main.py').read_bytes()).hexdigest())"])
    if raw.strip() != metadata['labelMainVersion']:
        raise RuntimeError('Live label entry point changed after staging')
    # Every copied source file was exercised inside the actual image. Detect any
    # candidate edit since the successful checks, including unmodified hotfixes.
    for name, expected in metadata['candidateVersions'].items():
        path = stage / name
        if path.resolve().is_relative_to(stage) is False or path.is_symlink() or digest(path) != expected:
            raise RuntimeError('Candidate changed after staging: ' + name)
    new_files = {'public/work-access-ui.mjs', 'public/work-access.css'}
    source_public = {str(p.relative_to(source)) for p in (source / 'public').rglob('*')
                     if p.is_file() and p.suffix in ('.mjs', '.js', '.css', '.html')}
    candidate_public = {str(p.relative_to(stage / 'hub')) for p in (stage / 'hub/public').rglob('*')
                        if p.is_file() and p.suffix in ('.mjs', '.js', '.css', '.html')}
    if source_public != candidate_public - new_files:
        raise RuntimeError('The live HUB asset list changed after staging')
    for name in source_public | {'account-policy.mjs'}:
        if name not in metadata['hubVersions'] and digest(source / name) != digest(stage / 'hub' / name):
            raise RuntimeError('A live HUB asset changed after staging: ' + name)
    expected_label = {str(p.relative_to(stage / 'label')): digest(p)
                      for p in (stage / 'label').rglob('*')
                      if p.is_file() and p.suffix in ('.py', '.mjs', '.js', '.css', '.html')}
    expected_label.pop('backend/hub_admin.py', None)
    expected_label['backend/main.py'] = metadata['labelMainVersion']
    code = """import hashlib,json
from pathlib import Path
root=Path('/app')
print(json.dumps({str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest()
 for folder in ('backend','web') for p in (root/folder).rglob('*')
 if p.is_file() and not p.is_symlink() and p.suffix in ('.py','.mjs','.js','.css','.html')}))
"""
    actual_label = json.loads(h.run(['docker', 'exec', label['Id'], 'python', '-c', code]))
    if actual_label != expected_label:
        raise RuntimeError('Live label/packing source changed after staging; restage to recheck compatibility')
    return source, metadata


def make_compose(h, root, effective, mounts, config, destination):
    candidate = h.compose_candidate(effective, mounts, config)
    h.save_compose(destination, candidate)
    combined = h.normalize_compose(json.loads(h.run([
        'docker', 'compose', '-f', str(root / 'compose.yaml'), '-f', str(destination),
        'config', '--format', 'json'], cwd=root)))
    if set(combined['services']) != set(effective['services']):
        raise RuntimeError('Compose service list changed')
    for name in effective['services']:
        if name != 'app' and combined['services'][name] != effective['services'][name]:
            raise RuntimeError('Compose would change an unrelated service')
    before, after = copy.deepcopy(effective['services']['app']), copy.deepcopy(combined['services']['app'])
    before.pop('volumes', None)
    after.pop('volumes', None)
    if before != after:
        raise RuntimeError('Compose would change unrelated application settings')
    before_mounts = {v['target']: v for v in effective['services']['app'].get('volumes', [])}
    after_mounts = {v['target']: v for v in combined['services']['app'].get('volumes', [])}
    if set(after_mounts) != set(before_mounts) | set(mounts):
        raise RuntimeError('Compose changed the application mount list')
    for target, old in before_mounts.items():
        if target not in mounts and after_mounts[target] != old:
            raise RuntimeError('Compose changed an existing business hotfix mount')
    for target, source in mounts.items():
        row = after_mounts.get(target, {})
        if row.get('source') != str(source) or row.get('type') != 'bind' or row.get('read_only') is not True:
            raise RuntimeError('Compose did not preserve a read-only integration mount')
    return candidate


def request(opener, url, data=None, headers=None):
    req = Request(url, data=json.dumps(data).encode() if data is not None else None, headers=headers or {})
    try:
        response = opener.open(req, timeout=20)
    except HTTPError as error:
        response = error
    with response:
        raw = response.read(1048577)
        if len(raw) > 1048576:
            raise RuntimeError('Verification response exceeded the limit')
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            result = None
        return response.status, result


def check_admin(h, hub_id, hub_origin, label_origin, account):
    temporary = h.hub_tool(hub_id, {'operation': 'login', **account})
    jar = http.cookiejar.CookieJar()
    jar.set_cookie(http.cookiejar.Cookie(0, 'hub_session', temporary['token'], None, False,
        urlsplit(hub_origin).hostname, False, False, '/', True, True, None, True, None, None, {'HttpOnly': None}, False))
    opener = build_opener(HTTPCookieProcessor(jar), h.NoRedirect())
    path = hub_origin + '/api/admin/users/' + account['id'] + '/work-access'
    headers = {'Content-Type': 'application/json', 'Origin': hub_origin}
    try:
        if request(build_opener(h.NoRedirect()), path, {'action': 'catalog'}, headers)[0] != 401:
            raise RuntimeError('Unauthenticated administration was not denied')
        status, session = request(opener, hub_origin + '/api/session')
        if status != 200 or session.get('user', {}).get('role') != 'master':
            raise RuntimeError('Verification master session failed')
        if request(opener, path, {'action': 'catalog'}, headers)[0] != 403:
            raise RuntimeError('Administration CSRF check failed')
        status, catalog = request(opener, path, {'action': 'catalog'}, {**headers, 'X-CSRF-Token': session['csrf']})
        if status != 200 or not isinstance(catalog, dict) or catalog.get('targetHubId') != account['id']:
            raise RuntimeError('HTTPS HUB-to-label master-proof exchange failed')
        if catalog.get('linkedUserId') != account['owner_id']:
            raise RuntimeError('Explicit owner mapping was not preserved')
        owners = [u for u in catalog.get('users', []) if u.get('id') == account['owner_id']]
        if len(owners) != 1 or owners[0].get('owner') is not True:
            raise RuntimeError('Native owner protection was not preserved')
        if not {'labels', 'packing'} <= set(catalog.get('menus', {})):
            raise RuntimeError('Native menu catalog missing required entries')
        if request(build_opener(h.NoRedirect()), label_origin + '/hub-admin/access', {'code': '0' * 64}, {'Content-Type': 'application/json'})[0] != 401:
            raise RuntimeError('The native administration bridge requires service authentication')
        print('PASS: real HTTPS master-proof exchange, readable native catalog, CSRF, explicit mapping and owner protection', flush=True)
    finally:
        h.hub_tool(hub_id, {'operation': 'logout', 'token': temporary['token']})


def activate(h, stage):
    root = h.ROOT
    if (root / 'deploy/work-access-active.json').exists():
        raise RuntimeError('A work-access activation record exists; inspect before rerunning')
    hub_id = h.one_id(['docker', 'ps', '-q', '--filter', 'label=com.scm.work-hub=app'])
    label_id = h.one_id(['docker', 'compose', 'ps', '-q', 'app'])
    hub, label = h.inspect(hub_id), h.inspect(label_id)
    source, metadata = verify_stage(h, root, stage, hub, label)
    active_path = root / 'deploy/hub-sso-active.json'
    active = json.loads(active_path.read_text())
    hub_origin, label_origin = h.origin(active['hub_origin']), h.origin(active['label_origin'])
    plan = json.loads((root / 'deploy/hub-owner-link.json').read_text())
    account = {'id': plan['hub']['id'], 'username': plan['hub']['username'], 'owner_id': plan['label_owner']['id']}
    h.hub_tool(hub_id, {'operation': 'verify', 'id': account['id'], 'username': account['username']})
    config = h.env_of(label).get('LABEL_HUB_CONFIG')
    if not config or not config.startswith('/'):
        raise RuntimeError('Expected an existing label SSO configuration mount')
    effective = h.normalize_compose(json.loads(h.run(['docker', 'compose', 'config', '--format', 'json'], cwd=root)))
    recovery = Path(tempfile.mkdtemp(prefix='work-access-switch-', dir=root / 'source-backups'))
    os.chmod(recovery, 0o700)
    shutil.copy2(h.__file__, recovery / 'activate.py')
    shutil.copy2(__file__, recovery / 'activate_work_access.py')
    state = {'hub': hub, 'label': label, 'switches': [], 'completed': False,
             'override_existed': (root / 'compose.override.yaml').is_file(),
             'pointers': backup_pointers(root, recovery)}
    h.save(recovery / 'state.json', state)
    if state['override_existed']:
        shutil.copy2(root / 'compose.override.yaml', recovery / 'compose.override.original')
    for container, snapshot, name in (
        (hub_id, h.hub_tool(hub_id, {'operation': 'backup'}), 'hub.sqlite'),
        (label_id, h.label_tool(label_id, {'operation': 'backup', 'owner_id': account['owner_id']}), 'label.sqlite')):
        h.run(['docker', 'cp', container + ':' + snapshot['path'], str(recovery / name)])
        os.chmod(recovery / name, 0o600)
        with sqlite3.connect((recovery / name).as_uri() + '?mode=ro', uri=True) as db:
            if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
                raise RuntimeError('Database backup validation failed')
    print('BACKUPS VERIFIED:', recovery, flush=True)
    # Retain operational CLI modules in addition to the runtime modules copied
    # during staging. Never copy environment files or data into a source release.
    for path in source.iterdir():
        if path.is_file() and not path.is_symlink() and (path.suffix == '.mjs' or path.name == 'package.json'):
            target = stage / 'hub' / path.name
            if not target.exists():
                shutil.copy2(path, target)
    for path in (stage / 'hub').rglob('*'):
        if path.is_symlink():
            raise RuntimeError('Symlinks are not allowed in the candidate')
        os.chmod(path, 0o755 if path.is_dir() else 0o644)
    os.chmod(stage / 'hub', 0o755)
    mounts = {'/app/backend/main.py': stage / 'label/backend/main.py',
              '/app/backend/hub_admin.py': stage / 'label/backend/hub_admin.py'}
    for path in mounts.values():
        os.chmod(path, 0o644)
    candidate_file = recovery / 'compose.override.candidate.yaml'
    make_compose(h, root, effective, mounts, config, candidate_file)
    hub_spec = h.spec_for(hub, mounts={'/hub-sso': stage / 'hub'})
    label_spec = h.spec_for(label, mounts=mounts)
    # Configuration, clients and their secrets are intentionally byte-identical.
    if hub_spec['Env'] != hub['Config']['Env'] or label_spec['Env'] != label['Config']['Env']:
        raise RuntimeError('Unexpected authentication environment changes')
    h.save(recovery / 'hub-new.json', hub_spec)
    h.save(recovery / 'label-new.json', label_spec)
    engine = h.Engine()
    changed = False
    try:
        changed = True
        shutil.copy2(candidate_file, root / 'compose.override.yaml')
        print('SWITCHING HUB...', flush=True)
        new_hub = h.replace(engine, hub, hub_spec, recovery.name, state, recovery / 'state.json')
        h.wait_health(new_hub, 'hub')
        print('SWITCHING LABEL/PACKING...', flush=True)
        new_label = h.replace(engine, label, label_spec, recovery.name, state, recovery / 'state.json')
        h.wait_health(new_label, 'label')
        h.check_sso(new_hub, hub_origin, label_origin, account)
        check_admin(h, new_hub, hub_origin, label_origin, account)
        for route, marker in (('/work-access-ui.mjs', b'/work-access'), ('/work-access.css', b'.work-access-dialog')):
            from urllib.request import urlopen
            with urlopen(hub_origin + route, timeout=15) as response:
                if response.status != 200 or marker not in response.read(131073):
                    raise RuntimeError('New administration assets unavailable')
        active.update(hub=new_hub, label=new_label, recovery=str(recovery))
        h.save(active_path, active)
        (root / 'deploy/hub-sso-stage-path').write_text(str(stage / 'hub') + '\n')
        (root / 'deploy/label-sso-stage-path').write_text(str(stage / 'label') + '\n')
        h.save(root / 'deploy/work-access-active.json', {'stage': str(stage), 'recovery': str(recovery), 'hub': new_hub, 'label': new_label})
        state['completed'] = True
        h.save(recovery / 'state.json', state)
    except BaseException:
        if changed:
            restore(h, recovery, state)
        raise
    # Old source directories stay intact; stopped duplicates can be recreated
    # from private inspect snapshots if a later manual rollback is required.
    for switch in state['switches']:
        subprocess.run(['docker', 'rm', switch['old_id']], capture_output=True)
    print('WORK ACCESS ACTIVE:', hub_origin, flush=True)
    print('Open Admin > account > detailed work permissions for label/packing.')
    print('RECOVERY:', recovery)
    print('No account grants, passwords, service secrets or business records were changed by activation.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-host', required=True)
    parser.add_argument('--helper', type=Path)
    parser.add_argument('--stage', type=Path)
    parser.add_argument('--rollback', type=Path)
    args = parser.parse_args()
    if os.geteuid() != 0 or socket.gethostname() != args.expected_host:
        raise SystemExit('STOP: Run as root on the expected HUB/label host.')
    def interrupted(*unused):
        raise InterruptedError('Work-access deployment interrupted')
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    if args.rollback:
        recovery = args.rollback.resolve()
        h = helper_module(recovery / 'activate.py')
        if recovery.parent != h.ROOT / 'source-backups' or not recovery.name.startswith('work-access-switch-'):
            raise RuntimeError('Unexpected recovery path')
        state = json.loads((recovery / 'state.json').read_text())
        restore(h, recovery, state)
        return
    if not args.helper or not args.stage:
        raise SystemExit('--helper and --stage are required')
    h = helper_module(args.helper)
    activate(h, args.stage.resolve())


if __name__ == '__main__':
    main()
