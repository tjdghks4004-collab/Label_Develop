import copy
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('register', Path(__file__).with_name('register_client.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class RegistrationTest(unittest.TestCase):
    def test_clients_preserved_and_rotation_rejected(self):
        old = {'label': {'secret': 'a', 'callback': 'label'}, 'packing': {'secret': 'b', 'callback': 'packing'}}
        original = copy.deepcopy(old)
        result = m.add_client(old, 'logistics/callback', 'c')
        self.assertEqual(old, original)
        self.assertEqual({k: result[k] for k in old}, old)
        with self.assertRaises(RuntimeError): m.add_client(result, 'new', 'new')
        with self.assertRaises(RuntimeError): m.add_client({}, 'new', 'new')

    def exercise(self, fail):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'deploy').mkdir()
            (root / 'source-backups').mkdir()
            clients = {'label': {'secret': 'a'}, 'packing': {'secret': 'b'}}
            setting = json.dumps(clients)
            oldenv = 'HUB_SSO_CLIENTS=' + setting + '\n'
            (root / 'deploy/hub-sso.env').write_text(oldenv)
            oldactive = {'hub': 'old', 'label': 'label', 'hub_origin': 'https://hub.example', 'label_origin': 'https://label.example'}
            (root / 'deploy/hub-sso-active.json').write_text(json.dumps(oldactive))
            (root / 'deploy/hub-owner-link.json').write_text(json.dumps({'hub': {'id': 'master-id', 'username': 'master', 'role': 'master', 'active': True}, 'label_owner': {'id': 'owner-id'}, 'hub_backup': '/private/backup'}))
            (root / 'compose.override.yaml').write_text('original')
            helperpath = root / 'helper.py'; helperpath.write_text('# helper')
            info = {'Config': {'Env': ['HUB_SSO_CLIENTS=' + setting]}}
            calls = []
            def save(path, data):
                path.write_text(json.dumps(data)); path.chmod(0o600)
            def run(command):
                calls.append(command)
                if command[1] == 'cp':
                    with sqlite3.connect(command[-1]) as db: db.execute('CREATE TABLE backup_check(id)')
            def replace(engine, hub, candidate, tag, state, state_path):
                state['switches'].append({'old_id': 'old', 'new_id': 'new'})
                calls.append('replace')
                return 'new'
            def check(*args):
                self.assertEqual(args[-1], {'id': 'master-id', 'username': 'master', 'owner_id': 'owner-id'})
                calls.append('check')
                if fail: raise RuntimeError('simulated HTTPS failure')
            def restore(engine, state, recovery):
                calls.append('restore')
                (root / 'deploy/hub-sso.env').write_text((recovery / 'hub-sso.env.original').read_text())
            fake = SimpleNamespace(ROOT=root, origin=lambda v: v,
                one_id=lambda cmd: 'old' if 'ps' == cmd[1] else 'label',
                inspect=lambda container: info if container != 'new' else {'Config': {'Env': ['HUB_SSO_CLIENTS='+calls[-1]['candidate']]}},
                env_of=lambda obj: dict(v.split('=',1) for v in obj['Config']['Env']),
                hub_tool=lambda *args: {'path': '/backup'}, run=run, save=save,
                Engine=lambda: None, replace=replace, wait_health=lambda *args: None,
                check_sso=check, restore=restore)
            def candidate(hub, updates):
                calls.append({'candidate': updates['HUB_SSO_CLIENTS']})
                return updates
            fake.spec_for = candidate
            candidate_value = None
            def inspection(container):
                if container == 'new':
                    value = next(c['candidate'] for c in calls if isinstance(c, dict))
                    return {'Config': {'Env': ['HUB_SSO_CLIENTS='+value]}}
                return info
            fake.inspect = inspection
            loader = SimpleNamespace(exec_module=lambda module: None)
            with patch.object(m.importlib.util, 'spec_from_file_location', return_value=SimpleNamespace(loader=loader)), patch.object(m.importlib.util, 'module_from_spec', return_value=fake), patch.object(m.socket, 'gethostname', return_value='test-host'), patch.object(m.os, 'geteuid', return_value=0), patch('sys.argv', ['register', '--helper', str(helperpath), '--logistics-origin', 'https://logistics.example', '--expected-host', 'test-host']):
                if fail:
                    with self.assertRaisesRegex(RuntimeError, 'simulated'): m.main()
                    self.assertIn('restore', calls)
                    self.assertEqual((root / 'deploy/hub-sso.env').read_text(), oldenv)
                    self.assertEqual(json.loads((root / 'deploy/hub-sso-active.json').read_text()), oldactive)
                    self.assertNotIn(['docker', 'rm', 'old'], calls)
                else:
                    m.main()
                    new = json.loads((root / 'deploy/hub-sso.env').read_text().split('=',1)[1])
                    self.assertEqual(new['label'], clients['label'])
                    self.assertEqual(new['packing'], clients['packing'])
                    self.assertEqual(len(new['logistics']['secret']), 64)
                    self.assertEqual(new['logistics']['callback'], 'https://logistics.example/auth/hub/callback')
                    self.assertEqual((root / 'deploy/hub-sso.env').stat().st_mode & 0o777, 0o600)
                    self.assertEqual(calls[-1], ['docker', 'rm', 'old'])
                    self.assertNotIn('restore', calls)

    def test_success_preserves_existing_clients(self): self.exercise(False)
    def test_https_failure_restores_old_configuration(self): self.exercise(True)


if __name__ == '__main__': unittest.main()
