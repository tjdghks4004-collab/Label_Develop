"""Add the independent logistics client while preserving existing SSO clients."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import sqlite3
import tempfile


def add_client(clients, callback, secret):
    if not isinstance(clients, dict) or not {'label', 'packing'} <= clients.keys():
        raise RuntimeError('Existing label and packing clients are required')
    if 'logistics' in clients:
        raise RuntimeError('Logistics is already configured; refusing to rotate its key')
    result = dict(clients)
    result['logistics'] = {'secret': secret, 'callback': callback}
    return result


def write_env(path, value):
    temporary = path.with_suffix('.new')
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write('HUB_SSO_CLIENTS=' + value + '\n')
    os.replace(temporary, path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--helper', type=Path, required=True)
    parser.add_argument('--logistics-origin', required=True)
    parser.add_argument('--expected-host', required=True)
    args = parser.parse_args()
    def interrupted(*unused):
        raise InterruptedError("Client registration interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    if os.geteuid() != 0 or socket.gethostname() != args.expected_host:
        raise SystemExit('STOP: wrong host or missing root permissions')
    spec = importlib.util.spec_from_file_location('activation', args.helper)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    root = helper.ROOT
    callback = helper.origin(args.logistics_origin) + '/auth/hub/callback'
    active_path = root / 'deploy/hub-sso-active.json'
    active = json.loads(active_path.read_text())
    plan = json.loads((root / 'deploy/hub-owner-link.json').read_text())
    account = {'id': plan['hub']['id'], 'username': plan['hub']['username'],
               'owner_id': plan['label_owner']['id']}
    if not all(isinstance(value, str) and value for value in account.values()):
        raise RuntimeError('Invalid owner link plan')
    hub_id = helper.one_id(['docker', 'ps', '-q', '--filter', 'label=com.scm.work-hub=app'])
    label_id = helper.one_id(['docker', 'compose', 'ps', '-q', 'app'])
    hub, label = helper.inspect(hub_id), helper.inspect(label_id)
    env = helper.env_of(hub)
    clients = json.loads(env.get('HUB_SSO_CLIENTS') or '{}')
    env_path = root / 'deploy/hub-sso.env'
    persisted = env_path.read_text().strip()
    if persisted != 'HUB_SSO_CLIENTS=' + env['HUB_SSO_CLIENTS']:
        raise RuntimeError('Persisted HUB configuration differs from the running container')
    secret = secrets.token_hex(32)
    updated = json.dumps(add_client(clients, callback, secret), separators=(',', ':'))
    helper.hub_tool(hub_id, {'operation': 'verify', 'id': account['id'], 'username': account['username']})
    recovery = Path(tempfile.mkdtemp(prefix='hub-client-switch-', dir=root / 'source-backups'))
    os.chmod(recovery, 0o700)
    shutil.copy2(args.helper, recovery / 'activate.py')
    shutil.copy2(active_path, recovery / 'active.original.json')
    shutil.copy2(env_path, recovery / 'hub-sso.env.original')
    shutil.copy2(root / 'compose.override.yaml', recovery / 'compose.override.original')
    state = {'hub': hub, 'label': label, 'switches': [], 'override_existed': True,
             'hub_env_existed': True, 'completed': False}
    helper.save(recovery / 'state.json', state)
    snapshot = helper.hub_tool(hub_id, {'operation': 'backup'})
    helper.run(['docker', 'cp', hub_id + ':' + snapshot['path'], str(recovery / 'hub.sqlite')])
    with sqlite3.connect((recovery / 'hub.sqlite').as_uri() + '?mode=ro', uri=True) as db:
        if db.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise RuntimeError('HUB backup check failed')
    helper.save(recovery / 'logistics-transfer.json', {'secret': secret, 'origin': args.logistics_origin})
    candidate = helper.spec_for(hub, {'HUB_SSO_CLIENTS': updated})
    engine = helper.Engine()
    try:
        new_id = helper.replace(engine, hub, candidate, recovery.name, state, recovery / 'state.json')
        helper.wait_health(new_id, 'hub')
        helper.check_sso(new_id, active['hub_origin'], active['label_origin'], account)
        if json.loads(helper.env_of(helper.inspect(new_id))['HUB_SSO_CLIENTS']) != json.loads(updated):
            raise RuntimeError('Running client configuration mismatch')
        write_env(env_path, updated)
        active['hub'] = new_id
        active['recovery'] = str(recovery)
        helper.save(active_path, active)
        state['completed'] = True
        helper.save(recovery / 'state.json', state)
    except BaseException:
        helper.restore(engine, state, recovery)
        shutil.copy2(recovery / 'active.original.json', active_path)
        raise
    # Remove the stopped duplicate only after all checks and persistence succeed.
    helper.run(['docker', 'rm', hub_id])
    print('LOGISTICS CLIENT REGISTERED')
    print('EXISTING LABEL/PACKING SSO: PASS')
    print('PRIVATE TRANSFER FILE:', recovery / 'logistics-transfer.json')
    print('RECOVERY:', recovery)
    print('The logistics service has not yet been switched. Do not share the transfer file in chat.')


if __name__ == '__main__':
    main()
