"""HUB authentication adapter. Existing company and menu authorization stays authoritative."""
import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as URLRequest, HTTPRedirectHandler, build_opener

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

SCHEMA = """
CREATE TABLE IF NOT EXISTS hub_accounts(hub_id TEXT PRIMARY KEY,user_id TEXT UNIQUE NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS hub_sessions(local_token TEXT NOT NULL REFERENCES sessions(token) ON DELETE CASCADE,module TEXT NOT NULL,hub_token TEXT NOT NULL,PRIMARY KEY(local_token,module));
CREATE TABLE IF NOT EXISTS hub_states(state TEXT PRIMARY KEY,module TEXT NOT NULL,expires REAL NOT NULL);
"""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def denied(message, status=403, reauth=False):
    error = HTTPException(status, message)
    error.hub_reauth = reauth
    return error


class Adapter:
    def __init__(self, service, config):
        self.s = service
        self.origin = config['origin']
        parsed = urlsplit(self.origin)
        local = parsed.scheme == 'http' and parsed.hostname in ('localhost', '127.0.0.1')
        if not parsed.hostname or not (parsed.scheme == 'https' or local) or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise ValueError('Invalid HUB origin')
        self.clients = config['clients']
        if set(self.clients) != {'label', 'packing'} or any(not isinstance(x, str) or len(x) < 32 for x in self.clients.values()):
            raise ValueError('Configure separate label and packing secrets')
        if self.clients['label'] == self.clients['packing']:
            raise ValueError('Use distinct service secrets')
        self.opener = build_opener(NoRedirect())
        with self.s['db']() as c:
            c.executescript(SCHEMA)

    def remote(self, module, operation, **data):
        request = URLRequest(self.origin + '/api/sso/' + operation,
            data=json.dumps({'module': module, **data}).encode(),
            headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.clients[module]}, method='POST')
        try:
            with self.opener.open(request, timeout=5) as response:
                raw = response.read(65537)
            if len(raw) > 65536:
                raise ValueError('Response too large')
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError('Invalid response')
            return result
        except HTTPError as error:
            if error.code in (401, 403):
                raise denied('허브 로그인 또는 업무 접근 권한을 확인하세요.', error.code, True) from None
            raise denied('허브 인증 서버에 연결할 수 없습니다.', 503) from None
        except (URLError, OSError, ValueError):
            raise denied('허브 인증 서버에 연결할 수 없습니다.', 503) from None

    def identity(self, module, operation, **data):
        result = self.remote(module, operation, **data)
        user = result.get('user', {})
        if (not isinstance(user, dict) or not isinstance(user.get('id'), str)
                or not re.fullmatch(r'[a-f0-9-]{36}', user['id'])
                or user.get('active') is not True or module not in user.get('permissions', [])):
            raise denied('허브 계정 또는 접근 권한을 확인하세요.', 403, True)
        return result

    def authorize(self, request, module=None):
        token = digest(request.cookies.get('label_session', ''))
        with self.s['db']() as c:
            local = c.execute('SELECT u.id,s.csrf,a.hub_id FROM sessions s JOIN users u ON u.id=s.user_id JOIN hub_accounts a ON a.user_id=u.id WHERE s.token=? AND s.expires>? AND u.active=1', (token, time.time())).fetchone()
            if not local:
                raise denied('허브 로그인이 필요합니다.', 401, True)
            grants = c.execute('SELECT module,hub_token FROM hub_sessions WHERE local_token=?', (token,)).fetchall()
        allowed = []
        last = None
        for grant in grants:
            if module and grant['module'] != module:
                continue
            try:
                identity = self.identity(grant['module'], 'introspect', token=grant['hub_token'])['user']
                if identity['id'] != local['hub_id']:
                    raise denied('계정 연결을 확인하세요.', 401, True)
                allowed.append(dict(grant))
            except HTTPException as error:
                if error.status_code == 503:
                    raise
                last = error
        if not allowed:
            raise last or denied('해당 업무의 허브 인증이 필요합니다.', 401, True)
        return dict(local), allowed

    def begin(self, module):
        if module not in self.clients:
            raise denied('업무를 확인하세요.', 400)
        state = secrets.token_hex(32)
        with self.s['db'](True) as c:
            c.execute('DELETE FROM hub_states WHERE expires<?', (time.time(),))
            c.execute('INSERT INTO hub_states VALUES(?,?,?)', (digest(state), module, time.time() + 300))
        response = RedirectResponse(self.origin + '/sso/authorize?' + urlencode({'module': module, 'state': state}), status_code=302)
        response.set_cookie('label_hub_state', state, max_age=300, httponly=True, secure=self.s['SECURE'], samesite='lax', path='/auth/hub')
        return response

    def callback(self, request):
        state = request.query_params.get('state', '')
        code = request.query_params.get('code', '')
        if not re.fullmatch('[a-f0-9]{64}', state) or not re.fullmatch('[a-f0-9]{64}', code) or not secrets.compare_digest(state, request.cookies.get('label_hub_state', '')):
            raise denied('로그인 요청을 다시 시작하세요.', 400)
        with self.s['db'](True) as c:
            record = c.execute('SELECT * FROM hub_states WHERE state=? AND expires>?', (digest(state), time.time())).fetchone()
            if not record:
                raise denied('로그인 요청이 만료되었거나 사용되었습니다.', 401)
            c.execute('DELETE FROM hub_states WHERE state=?', (digest(state),))
            module = record['module']
        grant = self.identity(module, 'exchange', code=code)
        if not isinstance(grant.get('token'), str) or not re.fullmatch('[a-f0-9]{64}', grant['token']):
            raise denied('허브 인증 응답을 확인하세요.', 503)
        with self.s['db'](True) as c:
            user = c.execute('SELECT u.* FROM users u JOIN hub_accounts a ON a.user_id=u.id WHERE a.hub_id=? AND u.active=1', (grant['user']['id'],)).fetchone()
            if not user:
                raise denied('관리자가 허브 계정에 회사·라벨 계정을 연결해야 합니다.', 403)
            old_cookie = request.cookies.get('label_session', '')
            existing = c.execute('SELECT s.* FROM sessions s WHERE s.token=? AND s.user_id=? AND s.expires>?', (digest(old_cookie), user['id'], time.time())).fetchone()
            cookie = secrets.token_urlsafe(32)
            csrf = existing['csrf'] if existing else secrets.token_urlsafe(32)
            c.execute('INSERT INTO sessions VALUES(?,?,?,?)', (digest(cookie), user['id'], csrf, time.time() + self.s['TTL']))
            if existing:
                c.execute('INSERT INTO hub_sessions SELECT ?,module,hub_token FROM hub_sessions WHERE local_token=?', (digest(cookie), digest(old_cookie)))
            c.execute('DELETE FROM sessions WHERE token=? OR expires<?', (digest(old_cookie), time.time()))
            c.execute('INSERT INTO hub_sessions VALUES(?,?,?) ON CONFLICT(local_token,module) DO UPDATE SET hub_token=excluded.hub_token', (digest(cookie), module, grant['token']))
        response = RedirectResponse('/packing' if module == 'packing' else '/', status_code=302)
        response.set_cookie('label_session', cookie, max_age=self.s['TTL'], httponly=True, secure=self.s['SECURE'], samesite='lax', path='/')
        response.delete_cookie('label_hub_state', path='/auth/hub')
        return response


def install(app, service, config=None):
    config_path = os.environ.get('LABEL_HUB_CONFIG')
    if config is None:
        if not config_path:
            raise RuntimeError('LABEL_HUB_CONFIG is required for this release')
        config = json.loads(Path(config_path).read_text())
    adapter = Adapter(service, config)
    # HUB credentials replace local temporary passwords. No local password data is changed.
    service['password_change_required'] = lambda c, u: False

    @app.get('/auth/hub')
    def begin(request: Request):
        return adapter.begin(request.query_params.get('module', 'label'))

    @app.get('/auth/hub/callback')
    def callback(request: Request):
        return adapter.callback(request)

    @app.get('/api/hub-access')
    def access():
        return {'ok': True}

    @app.get('/hub-sso.js')
    def script():
        javascript = """(()=>{
const module=location.pathname.startsWith('/packing')?'packing':'label';
const login=()=>{document.body?.replaceChildren();location.replace('/auth/hub?module='+module)};
const native=window.fetch.bind(window);
window.fetch=async(...args)=>{
 const input=args[0],url=new URL(typeof input==='string'||input instanceof URL?input:input.url,location.href);
 if(url.origin!==location.origin||!url.pathname.startsWith('/api/'))return native(...args);
 if(url.pathname==='/api/login'){login();return new Promise(()=>{});}
 const response=await native(...args);
 if(response.status===401){login();return new Promise(()=>{});}
 if(response.status===403){let value;try{value=await response.clone().json()}catch{}if(value?.hub_reauth){login();return new Promise(()=>{});}}
 if(url.pathname==='/api/logout'&&response.ok){document.body?.replaceChildren();location.replace(HUB_ORIGIN+'/login');return new Promise(()=>{});}
 return response;
};
const hide=()=>{for(const id of ['password','change-password']){const node=document.getElementById(id);if(node)node.hidden=true;}};
document.addEventListener('DOMContentLoaded',()=>{hide();new MutationObserver(hide).observe(document.body,{childList:true,subtree:true});});
setInterval(()=>{if(!document.hidden)fetch('/api/hub-access?module='+module).catch(()=>{});},30000);
document.addEventListener('visibilitychange',()=>{if(!document.hidden)fetch('/api/hub-access?module='+module).catch(()=>{});});
})();""".replace('HUB_ORIGIN', json.dumps(adapter.origin))
        return Response(javascript, media_type='application/javascript', headers={'Cache-Control': 'no-store'})

    @app.middleware('http')
    async def enforce(request, call_next):
        path = request.url.path
        if path == '/workspaces':
            return RedirectResponse(adapter.origin + '/', status_code=302)
        if path in ('/', '/index.html', '/packing', '/packing.html'):
            module = 'packing' if path.startswith('/packing') else 'label'
            try:
                await run_in_threadpool(adapter.authorize, request, module)
            except HTTPException as error:
                if error.status_code in (401, 403):
                    return RedirectResponse('/auth/hub?module=' + module, status_code=302)
                return JSONResponse({'detail': error.detail}, status_code=error.status_code, headers={'Cache-Control': 'no-store'})
        if path.startswith('/api/'):
            if request.method not in ('GET', 'HEAD', 'OPTIONS'):
                expected = os.environ.get('LABEL_PUBLIC_ORIGIN') or str(request.base_url).rstrip('/')
                if request.headers.get('origin') != expected:
                    return JSONResponse({'detail': '허용되지 않은 출처입니다.'}, status_code=403)
            if path in ('/api/login', '/api/signup', '/api/password') or (path.startswith('/api/users/') and path.endswith('/password')):
                return JSONResponse({'detail': '허브에서 로그인과 비밀번호를 관리하세요.'}, status_code=403, headers={'Cache-Control': 'no-store'})
            module = None if path in ('/api/me', '/api/logout') else ('packing' if path == '/api/packing' or path.startswith('/api/packing/') else 'label')
            if path == '/api/hub-access':
                module = request.query_params.get('module')
                if module not in adapter.clients:
                    return JSONResponse({'detail': '업무를 확인하세요.'}, status_code=400)
            try:
                local, grants = await run_in_threadpool(adapter.authorize, request, module)
                if path == '/api/logout' and request.method == 'POST':
                    if not secrets.compare_digest(request.headers.get('x-csrf-token', ''), local['csrf']):
                        raise denied('요청 검증에 실패했습니다.', 403)
                    for grant in grants:
                        try:
                            await run_in_threadpool(adapter.remote, grant['module'], 'logout', token=grant['hub_token'])
                        except HTTPException as error:
                            if error.status_code not in (401, 403):
                                raise
            except HTTPException as error:
                return JSONResponse({'detail': error.detail, 'hub_reauth': bool(getattr(error, 'hub_reauth', False))}, status_code=error.status_code, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
        response = await call_next(request)
        if path.startswith('/auth/hub'):
            response.headers['Referrer-Policy'] = 'no-referrer'
            response.headers['Cache-Control'] = 'no-store'
        return response
    return adapter
