"""Run inside an isolated copy of the real label image. Never use a production DATA path."""
import hashlib
import http.cookies
import json
import os
import secrets
import sqlite3
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

if not os.environ.get('LABEL_DATA_DIR','').startswith('/tmp/'):
    raise RuntimeError('Tests require disposable /tmp LABEL_DATA_DIR')

clients = {'label':secrets.token_hex(32),'packing':secrets.token_hex(32)}
identity = {'id':str(uuid.uuid4()),'active':True,'permissions':['label','packing']}
codes = {}
tokens = {}
status = {'outage':False}
class Provider(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers.get('content-length','0'))))
        module=data['module']
        code=200
        if self.headers.get('authorization')!='Bearer '+clients[module]:
            code,result=401,{}
        elif status['outage']:
            code,result=503,{}
        elif self.path.endswith('/exchange'):
            user=codes.pop(data.get('code'),None)
            if user is None:
                code,result=401,{}
            else:
                token=secrets.token_hex(32)
                tokens[token]=(module,user)
                result={'token':token,'user':user}
        else:
            record=tokens.get(data.get('token'))
            if not record or record[0]!=module:
                code,result=403,{}
            elif self.path.endswith('/logout'):
                tokens.clear()
                result={'ok':True}
            else:
                result={'user':record[1]}
        self.send_response(code)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps(result).encode())

provider=ThreadingHTTPServer(('127.0.0.1',0),Provider)
threading.Thread(target=provider.serve_forever,daemon=True).start()
config=Path('/tmp/hub-sso-check.json')
config.write_text(json.dumps({'origin':'http://127.0.0.1:'+str(provider.server_port),'clients':clients}))
os.environ['LABEL_HUB_CONFIG']=str(config)
os.environ['LABEL_SECURE_COOKIE']='false'

from backend import main as m
from backend.hub_sso import Adapter
from fastapi import HTTPException
from starlette.requests import Request
adapter=Adapter(vars(m),json.loads(config.read_text()))

def request(path,cookie='',query=''):
    return Request({'type':'http','method':'GET','scheme':'http','server':('label.test',80),'path':path,'raw_path':path.encode(),'query_string':query.encode(),'headers':[(b'host',b'label.test'),(b'cookie',cookie.encode())]})

def expect_denied(fn,statuses):
    try:
        fn()
    except HTTPException as error:
        assert error.status_code in statuses,(error.status_code,error.detail)
    else:
        raise AssertionError('Expected denied access')

company,user=str(uuid.uuid4()),str(uuid.uuid4())
with m.db(True) as c:
    c.execute('INSERT INTO companies VALUES(?,?,?)',(company,'SSO isolated test','brand'))
    c.execute('INSERT INTO users VALUES(?,?,?,?,?,?,1)',(user,'sso-check@example.test','SSO test',company,'brand',m.password_hash(secrets.token_urlsafe(24))))
    c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('owner_user_id',str(uuid.uuid4())))
    c.executemany('INSERT INTO menu_grants VALUES(?,?,?)',[(user,'labels','view'),(user,'packing','view')])
    c.execute('INSERT INTO hub_accounts VALUES(?,?)',(identity['id'],user))

def signin(module,local_cookie='',who=None):
    start=adapter.begin(module)
    state=parse_qs(urlsplit(start.headers['location']).query)['state'][0]
    state_cookie=http.cookies.SimpleCookie(start.headers['set-cookie'])['label_hub_state'].value
    code=secrets.token_hex(32)
    codes[code]=who or identity
    query='state='+state+'&code='+code
    req=request('/auth/hub/callback','label_hub_state='+state_cookie+('; '+local_cookie if local_cookie else ''),query)
    response=adapter.callback(req)
    cookies=http.cookies.SimpleCookie()
    for header,value in response.raw_headers:
        if header.lower()==b'set-cookie':cookies.load(value.decode())
    return 'label_session='+cookies['label_session'].value,req

try:
    expect_denied(lambda:adapter.authorize(request('/api/state'),'label'),(401,))
    packing_cookie,callback=signin('packing')
    expect_denied(lambda:adapter.callback(callback),(401,))
    local,_=adapter.authorize(request('/api/packing',packing_cookie),'packing')
    assert local['id']==user
    expect_denied(lambda:adapter.authorize(request('/api/state',packing_cookie),'label'),(401,))
    both,_=signin('label',packing_cookie)
    assert both!=packing_cookie
    adapter.authorize(request('/api/packing',both),'packing')
    expect_denied(lambda:adapter.authorize(request('/api/packing',packing_cookie),'packing'),(401,))
    adapter.authorize(request('/api/state',both),'label')
    with m.db() as c:
        local=m.auth(request('/api/state',both),c)
        assert local['company_id']==company and local['role']=='brand'
        m.gate_menu(c,local,'labels')
        expect_denied(lambda:m.gate_menu(c,local,'packing',True),(403,))
    assert m.password_change_required(None,None) is False
    expect_denied(lambda:signin('label',who={**identity,'id':str(uuid.uuid4())}),(403,))
    status['outage']=True
    expect_denied(lambda:adapter.authorize(request('/api/state',both),'label'),(503,))
    status['outage']=False
    tokens.clear()
    expect_denied(lambda:adapter.authorize(request('/api/state',both),'label'),(403,))
    both,_=signin('label',both)
    with m.db(True) as c:c.execute('UPDATE users SET active=0 WHERE id=?',(user,))
    expect_denied(lambda:adapter.authorize(request('/api/state',both),'label'),(401,))
    print('PASS: actual application import, HTTP code exchange, replay/state, label/packing isolation, company and menu preservation, explicit identity mapping, revocation, disabled account, HUB outage')
finally:
    provider.shutdown()
