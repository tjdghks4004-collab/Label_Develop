import importlib.util
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

spec = importlib.util.spec_from_file_location('hub_admin', Path(__file__).with_name('hub_admin.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'test.sqlite'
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
            except BaseException:
                c.rollback()
                raise
            finally:
                c.close()
        self.db = db
        with db() as c:
            c.executescript('''
CREATE TABLE companies(id TEXT PRIMARY KEY,name TEXT,kind TEXT);
CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT UNIQUE,name TEXT,company_id TEXT REFERENCES companies(id),role TEXT,password TEXT,active INTEGER);
CREATE TABLE menu_grants(user_id TEXT REFERENCES users(id),menu TEXT,level TEXT,PRIMARY KEY(user_id,menu));
CREATE TABLE business_managers(user_id TEXT PRIMARY KEY REFERENCES users(id),company_id TEXT REFERENCES companies(id),granted_by TEXT REFERENCES users(id),granted_at TEXT);
CREATE TABLE hub_accounts(hub_id TEXT PRIMARY KEY,user_id TEXT UNIQUE REFERENCES users(id));
CREATE TABLE sessions(token TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id));
CREATE TABLE orders(id TEXT PRIMARY KEY,company_id TEXT REFERENCES companies(id));
INSERT INTO companies VALUES('a','Brand A','brand'),('b','Brand B','brand'),('w','Warehouse','logistics');
INSERT INTO users VALUES('owner','owner-login','Owner','a','admin','unchanged-owner-password',1),('local','legacy-login','Legacy','a','brand','unchanged-password',1),('other','other-login','Other','b','brand','untouched',1);
INSERT INTO hub_accounts VALUES('master','owner'),('another','other');
INSERT INTO sessions VALUES('session','local');
INSERT INTO menu_grants VALUES('local','labels','manage'),('local','packing','view');
INSERT INTO business_managers VALUES('local','a','owner','old');
INSERT INTO orders VALUES('business-data','a');
''')
        self.service = {'db':db, 'is_owner':lambda c,u:u['id']=='owner', 'MENU_NAMES':{'labels':'Labels','packing':'Packing'}, 'password_hash':lambda v:'random-hash:'+v, 'timestamp':lambda:'now'}
        self.proof = {'actor':{'id':'master','role':'master','active':True},'target':{'id':'member','username':'new-member'},'action':'catalog'}
        self.used = False
        def remote(module, operation, **data):
            if data.get('code') != 'a'*64 or self.used:
                raise HTTPException(401, 'invalid proof')
            self.used = True
            return self.proof
        self.adapter = SimpleNamespace(s=self.service,clients={'label':'l'*64},remote=remote)
        self.app=FastAPI();self.bridge=m.install(self.app,self.adapter);self.client=TestClient(self.app)

    def tearDown(self):
        self.client.close();self.tmp.cleanup()

    def payload(self, local='local'):
        with self.db() as c:
            before=self.bridge.profile(c,c.execute('SELECT * FROM users WHERE id=?',(local,)).fetchone()) if local else None
        return {'localUserId':local,'expectedVersion':before['version'] if before else 'new','expectedLinkedUserId':None,'companyId':'a','role':'brand','menus':{'labels':'view'},'businessManager':False,'localActive':True,'reason':'Change for assignment'}

    def apply(self, payload):
        self.proof.update(action='apply',payload=payload)
        return self.client.post('/hub-admin/access',json={'code':'a'*64},headers={'Authorization':'Bearer '+'l'*64})

    def test_requires_service_key_and_live_master_proof(self):
        self.assertEqual(self.client.post('/hub-admin/access',json={'code':'a'*64}).status_code,401)
        self.proof['actor']['role']='member'
        self.assertEqual(self.apply(self.payload()).status_code,403)
        with self.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM hub_access_audit').fetchone()[0],0)

    def test_existing_user_mapping_restricts_manager_preserves_password_company_data_and_revokes_sessions(self):
        response=self.apply(self.payload());self.assertEqual(response.status_code,200,response.text)
        after=response.json()['after'];self.assertFalse(after['businessManager']);self.assertEqual(after['menus'],{'labels':'view'})
        with self.db() as c:
            self.assertEqual(c.execute('SELECT user_id FROM hub_accounts WHERE hub_id="member"').fetchone()[0],'local')
            self.assertEqual(c.execute('SELECT password FROM users WHERE id="local"').fetchone()[0],'unchanged-password')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM orders').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM sessions WHERE user_id="local"').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM hub_access_audit').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT company_id FROM users WHERE id="other"').fetchone()[0],'b')
        self.assertEqual(self.apply(self.payload()).status_code,401)

    def test_new_identity_is_explicit_no_name_matching(self):
        payload=self.payload(None);response=self.apply(payload);self.assertEqual(response.status_code,200,response.text)
        after=response.json()['after'];self.assertNotEqual(after['id'],'local');self.assertEqual(after['name'],'new-member');self.assertEqual(after['menus'],{'labels':'view'})
        self.assertNotIn('password',after)

    def test_owner_and_another_hub_mapping_cannot_be_taken(self):
        for local in ('owner','other'):
            with self.subTest(local=local):
                self.used=False;response=self.apply(self.payload(local));self.assertIn(response.status_code,(403,409))
        with self.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM hub_access_audit').fetchone()[0],0)

    def test_role_company_mismatch_unknown_menu_and_stale_version_are_atomic(self):
        for patch in ({'companyId':'w'},{'role':'admin'},{'menus':{'unknown':'manage'}},{'expectedVersion':'stale'},{'reason':''}):
            self.used=False;payload={**self.payload(),**patch};response=self.apply(payload);self.assertIn(response.status_code,(400,409),response.text)
        with self.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM hub_accounts WHERE hub_id="member"').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM business_managers WHERE user_id="local"').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM sessions WHERE user_id="local"').fetchone()[0],1)

    def test_connected_identity_cannot_switch_local_account(self):
        with self.db(True) as c:c.execute('INSERT INTO hub_accounts VALUES("member","local")')
        payload=self.payload(None);payload['expectedLinkedUserId']='local'
        self.assertEqual(self.apply(payload).status_code,409)

    def test_business_manager_requires_actor_local_mapping(self):
        self.proof['actor']['id']='unmapped-master'
        payload=self.payload();payload['businessManager']=True
        self.assertEqual(self.apply(payload).status_code,409)


if __name__=='__main__':unittest.main()
