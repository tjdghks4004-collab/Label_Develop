"""Master-authorized bridge to existing company-scoped menu grants.

No name/email matching, no owner reassignment, and no replacement of native
company, role, menu, or business-operation authorization functions.
"""
import hashlib
import json
import secrets
import time
import uuid

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

SCHEMA = '''
CREATE TABLE IF NOT EXISTS hub_access_audit(
 id INTEGER PRIMARY KEY, at REAL NOT NULL, actor_hub_id TEXT NOT NULL,
 target_hub_id TEXT NOT NULL, reason TEXT NOT NULL,
 before_json TEXT NOT NULL, after_json TEXT NOT NULL);
'''


def fail(message, status=400):
    raise HTTPException(status, message)


def version(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()


class AdminBridge:
    def __init__(self, adapter):
        self.adapter = adapter
        self.s = adapter.s
        with self.s['db'](True) as c:
            c.executescript(SCHEMA)

    def profile(self, c, row):
        if row is None:
            return None
        uid = row['id']
        linked = c.execute('SELECT hub_id FROM hub_accounts WHERE user_id=?', (uid,)).fetchone()
        owner = bool(self.s['is_owner'](c, row))
        manager = bool(c.execute('SELECT 1 FROM business_managers WHERE user_id=?', (uid,)).fetchone())
        grants = {r['menu']: r['level'] for r in c.execute('SELECT menu,level FROM menu_grants WHERE user_id=?', (uid,))}
        result = {k: row[k] for k in ('id', 'name', 'email', 'company_id', 'role', 'active')}
        result.update(linkedHubId=linked['hub_id'] if linked else None, owner=owner,
                      businessManager=manager, menus=grants)
        co = c.execute('SELECT name FROM companies WHERE id=?', (row['company_id'],)).fetchone()
        result['companyName'] = co['name'] if co else '회사 확인 필요'
        result['version'] = version(result)
        return result

    def linked_id(self, c, target):
        r = c.execute('SELECT user_id FROM hub_accounts WHERE hub_id=?', (target,)).fetchone()
        return r['user_id'] if r else None

    def catalog(self, c, target):
        users = c.execute('SELECT * FROM users ORDER BY name,id LIMIT 2001').fetchall()
        if len(users) > 2000:
            fail('계정이 많아 목록을 불러올 수 없습니다. 관리자에게 문의하세요.', 503)
        return {'targetHubId': target, 'linkedUserId': self.linked_id(c, target),
                'menus': self.s['MENU_NAMES'],
                'companies': [dict(r) for r in c.execute('SELECT id,name,kind FROM companies ORDER BY name,id')],
                'users': [self.profile(c, r) for r in users]}

    def apply(self, c, actor, target, data):
        allowed = {'localUserId', 'expectedVersion', 'expectedLinkedUserId', 'companyId',
                   'role', 'menus', 'businessManager', 'localActive', 'reason'}
        if not isinstance(data, dict) or set(data) != allowed:
            fail('세부 권한 설정 항목을 확인하세요.')
        reason = data['reason']
        if not isinstance(reason, str) or not 2 <= len(reason.strip()) <= 500:
            fail('변경 사유를 2~500자로 입력하세요.')
        if type(data['localActive']) is not bool:
            fail('업무 계정 사용 상태를 확인하세요.')
        if type(data['businessManager']) is not bool:
            fail('업무 총괄 설정을 확인하세요.')
        if not isinstance(data['menus'], dict) or any(k not in self.s['MENU_NAMES'] or v not in ('view', 'manage') for k, v in data['menus'].items()):
            fail('메뉴 권한을 확인하세요.')
        if not isinstance(data['companyId'], str) or not isinstance(data['expectedVersion'], str):
            fail('회사와 저장 버전을 확인하세요.')
        role = data['role']
        if role not in ('brand', 'scm', 'center', 'logistics'):
            fail('업무 역할을 확인하세요.')
        company = c.execute('SELECT * FROM companies WHERE id=?', (data['companyId'],)).fetchone()
        kind = 'brand' if role in ('brand', 'scm') else 'logistics'
        if not company or company['kind'] != kind:
            fail('회사 종류와 업무 역할이 맞지 않습니다.')
        current_id = self.linked_id(c, target['id'])
        if current_id != data['expectedLinkedUserId']:
            fail('계정 연결이 변경되었습니다. 다시 불러오세요.', 409)
        selected = data['localUserId']
        if selected is not None and not isinstance(selected, str):
            fail('연결할 계정을 확인하세요.')
        # Once connected, never move a HUB identity to a different business account.
        if current_id and selected != current_id:
            fail('기존 계정 연결은 이 화면에서 교체할 수 없습니다.', 409)
        row = c.execute('SELECT * FROM users WHERE id=?', (selected,)).fetchone() if selected else None
        if selected and not row:
            fail('업무 계정을 찾을 수 없습니다.', 404)
        before = self.profile(c, row)
        if before and before['owner']:
            fail('기존 최고 관리자 계정은 이 화면에서 변경할 수 없습니다.', 403)
        if before and before['linkedHubId'] not in (None, target['id']):
            fail('다른 허브 계정에 연결된 업무 계정입니다.', 409)
        if data['expectedVersion'] != (before['version'] if before else 'new'):
            fail('다른 창에서 권한이 변경되었습니다. 다시 불러오세요.', 409)
        manager = data['businessManager']
        if manager and role not in ('brand', 'scm'):
            fail('업무 총괄은 브랜드·SCM 역할만 지정할 수 있습니다.')
        actor_id = self.linked_id(c, actor['id'])
        if manager and not actor_id:
            fail('먼저 본인의 업무 계정을 연결한 뒤 업무 총괄을 지정하세요.', 409)
        if row is None:
            selected = str(uuid.uuid4())
            # Local login is disabled by the SSO adapter. Random credentials are
            # never returned; the opaque login ID is not an email address.
            password = self.s['password_hash'](secrets.token_urlsafe(32))
            c.execute('INSERT INTO users(id,email,name,company_id,role,password,active) VALUES(?,?,?,?,?,?,?)',
                      (selected, 'hub.' + target['id'], target['username'], company['id'], role, password, int(data['localActive'])))
        else:
            c.execute('UPDATE users SET company_id=?,role=?,active=? WHERE id=?', (company['id'], role, int(data['localActive']), selected))
        c.execute('INSERT INTO hub_accounts(hub_id,user_id) VALUES(?,?) ON CONFLICT(hub_id) DO NOTHING', (target['id'], selected))
        c.execute('DELETE FROM menu_grants WHERE user_id=?', (selected,))
        for menu, level in data['menus'].items():
            c.execute('INSERT INTO menu_grants(user_id,menu,level) VALUES(?,?,?)', (selected, menu, level))
        if manager:
            c.execute('INSERT INTO business_managers(user_id,company_id,granted_by,granted_at) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET company_id=excluded.company_id,granted_by=excluded.granted_by,granted_at=excluded.granted_at',
                      (selected, company['id'], actor_id, self.s['timestamp']()))
        else:
            c.execute('DELETE FROM business_managers WHERE user_id=?', (selected,))
        # Fresh SSO re-evaluates role, company and menus. Never delete business data.
        c.execute('DELETE FROM sessions WHERE user_id=?', (selected,))
        after = self.profile(c, c.execute('SELECT * FROM users WHERE id=?', (selected,)).fetchone())
        c.execute('INSERT INTO hub_access_audit(at,actor_hub_id,target_hub_id,reason,before_json,after_json) VALUES(?,?,?,?,?,?)',
                  (time.time(), actor['id'], target['id'], reason.strip(), json.dumps(before, ensure_ascii=False), json.dumps(after, ensure_ascii=False)))
        return {'before': before, 'after': after, 'reason': reason.strip()}

    def execute(self, proof):
        # This one-use proof is issued by the HUB for the exact request body.
        # The service key alone cannot impersonate a master or select a target.
        grant = self.adapter.remote('label', 'admin-proof', code=proof)
        actor, target, action = grant.get('actor', {}), grant.get('target', {}), grant.get('action')
        if actor.get('role') != 'master' or actor.get('active') is not True:
            fail('허브 마스터 권한이 필요합니다.', 403)
        if not isinstance(target.get('id'), str) or not isinstance(target.get('username'), str):
            fail('허브 계정 정보를 확인하세요.', 503)
        with self.s['db'](True) as c:
            if not c.in_transaction:
                c.execute('BEGIN IMMEDIATE')
            if action == 'catalog':
                return self.catalog(c, target['id'])
            if action == 'apply':
                return self.apply(c, actor, target, grant.get('payload'))
            fail('지원하지 않는 요청입니다.')


def install(app, adapter):
    bridge = AdminBridge(adapter)

    @app.post('/hub-admin/access')
    async def access(request: Request):
        if not secrets.compare_digest(request.headers.get('authorization', ''), 'Bearer ' + adapter.clients['label']):
            fail('서비스 인증이 필요합니다.', 401)
        if not request.headers.get('content-type', '').startswith('application/json'):
            fail('JSON 요청이 필요합니다.', 415)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 1024:
                fail('요청이 너무 큽니다.', 413)
        try:
            data = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            fail('요청 내용을 확인하세요.')
        if not isinstance(data, dict) or set(data) != {'code'} or not isinstance(data['code'], str) or len(data['code']) != 64:
            fail('인증 요청을 확인하세요.')
        result = await run_in_threadpool(bridge.execute, data['code'])
        return JSONResponse(result, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    return bridge
