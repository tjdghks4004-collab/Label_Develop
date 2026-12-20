"""Actual application compatibility checks; only run in an isolated test image."""
import os
from pathlib import Path

if not os.environ.get('LABEL_DATA_DIR', '').startswith('/tmp/'):
    raise RuntimeError('Disposable test data directory required')
# Run the existing real-application SSO and company-scope regression checks first.
exec(compile(Path('/check_staged.py').read_text(), '/check_staged.py', 'exec'))

from backend.hub_admin import AdminBridge
from types import SimpleNamespace
import uuid
import secrets

bridge = AdminBridge(SimpleNamespace(s=vars(m)))
actor_id, actor_local = str(uuid.uuid4()), str(uuid.uuid4())
second_company = str(uuid.uuid4())
with m.db(True) as c:
    c.execute('INSERT INTO companies VALUES(?,?,?)', (second_company, 'Other isolated company', 'brand'))
    c.execute('INSERT INTO users VALUES(?,?,?,?,?,?,1)', (actor_local, 'isolated-owner', 'Isolated owner', company, 'admin', m.password_hash(secrets.token_urlsafe(24))))
    c.execute("INSERT OR REPLACE INTO settings VALUES('owner_user_id',?)", (actor_local,))
    c.execute('INSERT INTO hub_accounts VALUES(?,?)', (actor_id, actor_local))
actor = {'id': actor_id, 'role': 'master', 'active': True}
target = {'id': str(uuid.uuid4()), 'username': 'isolated-member'}
payload = {'localUserId': None, 'expectedVersion': 'new', 'expectedLinkedUserId': None,
           'companyId': company, 'role': 'brand', 'localActive': True,
           'businessManager': False, 'menus': {'labels': 'view', 'packing': 'view'},
           'reason': 'Isolated compatibility check'}
with m.db(True) as c:
    result = bridge.apply(c, actor, target, payload)
    local_id = result['after']['id']
with m.db() as c:
    user = c.execute('SELECT * FROM users WHERE id=?', (local_id,)).fetchone()
    assert m.has_menu(c, user, 'labels')
    assert not m.has_menu(c, user, 'labels', True)
    assert m.has_menu(c, user, 'packing')
    assert not m.has_menu(c, user, 'packing', True)
    assert not m.has_menu(c, user, 'rates')
    assert m.can_read(c, user, company)
    assert not m.can_read(c, user, second_company)
    snapshot = bridge.profile(c, user)
payload.update(localUserId=local_id, expectedLinkedUserId=local_id,
               expectedVersion=snapshot['version'], businessManager=True)
with m.db(True) as c:
    bridge.apply(c, actor, target, payload)
with m.db() as c:
    user = c.execute('SELECT * FROM users WHERE id=?', (local_id,)).fetchone()
    assert m.is_business_manager(c, user)
    assert m.has_menu(c, user, 'rates', True)
    snapshot = bridge.profile(c, user)
payload.update(expectedVersion=snapshot['version'], businessManager=False)
with m.db(True) as c:
    bridge.apply(c, actor, target, payload)
with m.db() as c:
    user = c.execute('SELECT * FROM users WHERE id=?', (local_id,)).fetchone()
    assert not m.is_business_manager(c, user)
    assert not m.has_menu(c, user, 'rates')
    assert not m.can_read(c, user, second_company)
    assert c.execute('SELECT COUNT(*) FROM hub_access_audit WHERE target_hub_id=?', (target['id'],)).fetchone()[0] == 3
print('PASS: actual native menu levels, explicit identity creation, company isolation, business-manager enable/removal and audit')
