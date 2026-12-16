import importlib.util
import secrets
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

spec = importlib.util.spec_from_file_location('hub_sso', Path(__file__).with_name('hub_sso.py'))
hub_sso = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hub_sso)


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'label.db'
        @contextmanager
        def db(write=False):
            c = sqlite3.connect(self.path)
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys=ON')
            try:
                if write:
                    c.execute('BEGIN IMMEDIATE')
                yield c
                c.commit()
            except Exception:
                c.rollback()
                raise
            finally:
                c.close()
        self.db = db
        with db() as c:
            c.executescript('CREATE TABLE users(id TEXT PRIMARY KEY,company_id TEXT,role TEXT,active INTEGER); CREATE TABLE sessions(token TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),csrf TEXT,expires REAL);')
            c.executemany('INSERT INTO users VALUES(?,?,?,1)', [('local-a','company-a','brand'),('local-b','company-b','brand')])
        self.service = {'db':db, 'SECURE':False, 'TTL':28800, 'password_change_required':lambda c,u:True}
        app = FastAPI()
        @app.get('/api/me')
        def me():
            return {'ok':True}
        @app.get('/api/state')
        def state(request: Request):
            with db() as c:
                row = c.execute('SELECT u.company_id FROM users u JOIN sessions s ON s.user_id=u.id WHERE s.token=?', (hub_sso.digest(request.cookies.get('label_session','')),)).fetchone()
                return {'company':row['company_id']}
        @app.get('/api/packing')
        def packing():
            return {'ok':True}
        @app.post('/api/logout')
        def logout(request: Request):
            with db(True) as c:
                c.execute('DELETE FROM sessions WHERE token=?',(hub_sso.digest(request.cookies.get('label_session','')),))
            return {'ok':True}
        self.adapter=hub_sso.install(app,self.service,{'origin':'https://hub.test','clients':{'label':'l'*64,'packing':'p'*64}})
        self.hub_id='a'*8+'-'+ 'a'*4+'-'+ 'a'*4+'-'+ 'a'*4+'-'+ 'a'*12
        with db(True) as c:
            c.execute('INSERT INTO hub_accounts VALUES(?,?)',(self.hub_id,'local-a'))
        self.tokens={}
        self.codes={}
        self.outage=False
        def remote(module,operation,**data):
            if self.outage:
                raise hub_sso.denied('offline',503)
            if operation=='exchange':
                if data['code'] not in self.codes:
                    raise hub_sso.denied('used',401,True)
                identity=self.codes.pop(data['code'])
                token=secrets.token_hex(32)
                self.tokens[token]=(module,identity)
                return {'token':token,'user':identity}
            record=self.tokens.get(data['token'])
            if not record or record[0]!=module:
                raise hub_sso.denied('revoked',403,True)
            if operation=='logout':
                self.tokens.clear()
                return {'ok':True}
            return {'user':record[1]}
        self.adapter.remote=remote
        self.client=TestClient(app,base_url='https://label.test')

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def login(self,module='label',identity=None):
        response=self.client.get('/auth/hub?module='+module,follow_redirects=False)
        self.assertEqual(response.status_code,302)
        state=parse_qs(urlsplit(response.headers['location']).query)['state'][0]
        code=secrets.token_hex(32)
        self.codes[code]=identity or {'id':self.hub_id,'active':True,'permissions':['label','packing']}
        callback='/auth/hub/callback?state='+state+'&code='+code
        return self.client.get(callback,follow_redirects=False),callback

    def test_state_and_one_time_code(self):
        self.assertEqual(self.client.get('/auth/hub/callback?state='+'a'*64+'&code='+'b'*64).status_code,400)
        response,callback=self.login()
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.client.get(callback,follow_redirects=False).status_code,400)
        self.assertEqual(self.client.get('/api/state').json()['company'],'company-a')
        self.assertFalse(self.service['password_change_required'](None,None))

    def test_separate_scopes_and_shared_identity(self):
        self.login('packing')
        self.assertEqual(self.client.get('/api/packing').status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,401)
        self.assertEqual(self.client.get('/api/hub-access?module=label').status_code,401)
        cookie=self.client.cookies.get('label_session')
        self.login('label')
        self.assertNotEqual(cookie,self.client.cookies.get('label_session'))
        self.assertEqual(self.client.get('/api/packing').status_code,200)
        self.assertEqual(self.client.get('/api/state').status_code,200)
        self.assertEqual(self.client.get('/workspaces',follow_redirects=False).headers['location'],'https://hub.test/')

    def test_revoke_disable_outage_and_old_local_session(self):
        self.login()
        self.tokens.clear()
        response=self.client.get('/api/state')
        self.assertEqual(response.status_code,403)
        self.assertTrue(response.json()['hub_reauth'])
        self.login()
        self.outage=True
        self.assertEqual(self.client.get('/api/state').status_code,503)
        self.outage=False
        with self.db(True) as c:c.execute("UPDATE users SET active=0 WHERE id='local-a'")
        self.assertEqual(self.client.get('/api/state').status_code,401)
        with self.db(True) as c:
            c.execute("UPDATE users SET active=1 WHERE id='local-a'")
            c.execute('DELETE FROM hub_sessions')
        self.assertEqual(self.client.get('/api/state').status_code,401)

    def test_no_implicit_identity_link_and_csrf_before_logout(self):
        response,_=self.login(identity={'id':'b'*8+'-'+'b'*4+'-'+'b'*4+'-'+'b'*4+'-'+'b'*12,'active':True,'permissions':['label']})
        self.assertEqual(response.status_code,403)
        self.login()
        self.assertEqual(self.client.post('/api/login',json={}).status_code,403)
        self.assertEqual(self.client.post('/api/logout',json={}).status_code,403)
        self.assertTrue(self.tokens)
        cookie=self.client.cookies.get('label_session')
        with self.db() as c:csrf=c.execute('SELECT csrf FROM sessions WHERE token=?',(hub_sso.digest(cookie),)).fetchone()[0]
        response=self.client.post('/api/logout',json={},headers={'Origin':'https://label.test','X-CSRF-Token':csrf})
        self.assertEqual(response.status_code,200)
        self.assertFalse(self.tokens)
        self.assertEqual(self.client.get('/api/me').status_code,401)
        self.assertEqual(self.client.get('/packing',follow_redirects=False).headers['location'],'/auth/hub?module=packing')

if __name__=='__main__':unittest.main()
