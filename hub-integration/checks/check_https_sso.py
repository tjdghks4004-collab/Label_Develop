import contextlib,hashlib,http.client,http.cookies,importlib.util,json,os,secrets,sqlite3,ssl,subprocess,tempfile,threading,time,uuid,socket
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from fastapi import FastAPI,Request
from fastapi.responses import HTMLResponse,JSONResponse
from fastapi.testclient import TestClient

base=Path(__file__).resolve().parents[1]
hub_source=Path(os.environ['HUB_SOURCE_ROOT']).resolve()
if not (hub_source/'server.mjs').is_file():raise RuntimeError('HUB_SOURCE_ROOT must point to the HUB checkout')
def module(name,path):
 spec=importlib.util.spec_from_file_location(name,path);m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);return m
activation=module('activation',base/'activate.py');sso=module('sso',base/'hub_sso.py')
access=module('work_access',base/'activate_work_access.py');native_admin=module('native_admin',base/'hub_admin.py')
container='sso-https-test-'+uuid.uuid4().hex[:10]
def docker(args):return subprocess.check_output(['docker',*args],text=True).strip()
with tempfile.TemporaryDirectory(prefix='sso-https-') as directory:
 root=Path(directory);private=root/'key.pem';certificate=root/'cert.pem'
 subprocess.run(['openssl','req','-x509','-nodes','-newkey','rsa:2048','-sha256','-days','1','-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1','-keyout',str(private),'-out',str(certificate)],check=True,capture_output=True)
 old_cert=os.environ.get('SSL_CERT_FILE');os.environ['SSL_CERT_FILE']=str(certificate)
 context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(certificate,private)
 forwarding={'hub_port':None,'label_client':None}
 class Proxy(BaseHTTPRequestHandler):
  def log_message(self,*unused):pass
  def do_GET(self):self.forward()
  def do_POST(self):self.forward()
  def forward(self):
   headers={k:v for k,v in self.headers.items() if k.lower() not in ('connection','content-length')}
   data=self.rfile.read(int(self.headers.get('Content-Length','0')))
   if self.server.kind=='hub':
    connection=http.client.HTTPConnection('127.0.0.1',forwarding['hub_port'],timeout=15)
    connection.request(self.command,self.path,body=data,headers=headers)
    response=connection.getresponse();status=response.status;payload=response.read();response_headers=response.getheaders();connection.close()
   else:
    response=forwarding['label_client'].request(self.command,self.path,headers=headers,content=data,follow_redirects=False)
    status=response.status_code;payload=response.content;response_headers=list(response.headers.multi_items())
   self.send_response(status)
   for key,value in response_headers:
    if key.lower() not in ('connection','transfer-encoding','content-length'):self.send_header(key,value)
   self.send_header('Content-Length',str(len(payload)));self.end_headers();self.wfile.write(payload)
 servers=[]
 for kind in ('hub','label'):
  server=ThreadingHTTPServer(('127.0.0.1',0),Proxy);server.kind=kind;server.socket=context.wrap_socket(server.socket,server_side=True);servers.append(server)
  threading.Thread(target=server.serve_forever,daemon=True).start()
 hub_origin='https://127.0.0.1:'+str(servers[0].server_port);label_origin='https://127.0.0.1:'+str(servers[1].server_port)
 clients={name:secrets.token_hex(32) for name in ('label','packing')}
 app=FastAPI();database=root/'label.sqlite';owner_id=str(uuid.uuid4())
 @contextlib.contextmanager
 def db(write=False):
  c=sqlite3.connect(database);c.row_factory=sqlite3.Row;c.execute('PRAGMA foreign_keys=ON')
  try:
   if write:c.execute('BEGIN IMMEDIATE')
   yield c;c.commit()
  except Exception:c.rollback();raise
  finally:c.close()
 with db() as c:
  c.executescript('CREATE TABLE users(id TEXT PRIMARY KEY,email TEXT,name TEXT,company_id TEXT,role TEXT,active INTEGER);CREATE TABLE sessions(token TEXT PRIMARY KEY,user_id TEXT REFERENCES users(id),csrf TEXT,expires REAL);CREATE TABLE companies(id TEXT PRIMARY KEY,name TEXT,kind TEXT);CREATE TABLE business_managers(user_id TEXT PRIMARY KEY,company_id TEXT,granted_by TEXT,granted_at TEXT);CREATE TABLE menu_grants(user_id TEXT,menu TEXT,level TEXT);')
  c.execute('INSERT INTO companies VALUES(?,?,?)',('test-company','Synthetic company','brand'))
  c.execute('INSERT INTO users VALUES(?,?,?,?,?,1)',(owner_id,'synthetic-owner','Synthetic owner','test-company','admin'))
 @app.get('/')
 def index():return HTMLResponse('label')
 @app.get('/packing')
 def packing():return HTMLResponse('packing')
 @app.get('/api/me')
 def me(request:Request):
  with db() as c:
   row=c.execute('SELECT s.csrf,u.id FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=?',(sso.digest(request.cookies.get('label_session','')),)).fetchone()
   return {'csrf':row['csrf'],'user':{'id':row['id']}}
 @app.post('/api/logout')
 def logout(request:Request):
  with db(True) as c:c.execute('DELETE FROM sessions WHERE token=?',(sso.digest(request.cookies.get('label_session','')),))
  response=JSONResponse({'ok':True});response.delete_cookie('label_session',path='/');return response
 service={'db':db,'SECURE':True,'TTL':28800,'password_change_required':lambda c,u:True,'is_owner':lambda c,u:u['id']==owner_id,'MENU_NAMES':{'labels':'Labels','packing':'Packing'}}
 adapter=sso.install(app,service,{'origin':hub_origin,'clients':clients})
 native_admin.install(app,adapter)
 forwarding['label_client']=TestClient(app,base_url=label_origin)
 (root/'start.mjs').write_text("import {openStore} from '/hub-sso/store.mjs';import {createApp} from '/hub-sso/server.mjs';const s=openStore(process.env.HUB_DB_PATH);const u=s.addUser('test-owner','unused');s.ensureMaster('test-owner');s.db.close();createApp({dbPath:process.env.HUB_DB_PATH,secureCookies:true,publicOrigin:process.env.PUBLIC_ORIGIN}).listen(Number(process.env.PORT),'0.0.0.0');")
 try:
  provider={name:{'secret':key,'callback':label_origin+'/auth/hub/callback'} for name,key in clients.items()}
  with socket.socket() as listener:listener.bind(('127.0.0.1',0));hub_port=listener.getsockname()[1]
  docker(['run','-d','--name',container,'--network','host','--tmpfs','/appdata:rw','--mount','type=bind,src='+str(hub_source)+',dst=/hub-sso,readonly','--mount','type=bind,src='+str(root/'start.mjs')+',dst=/start.mjs,readonly','-e','HUB_DB_PATH=/appdata/hub.sqlite','-e','PORT='+str(hub_port),'-e','NODE_EXTRA_CA_CERTS=/fixture-cert.pem','--mount','type=bind,src='+str(certificate)+',dst=/fixture-cert.pem,readonly','-e','PUBLIC_ORIGIN='+hub_origin,'-e','HUB_SSO_CLIENTS='+json.dumps(provider),'node:24-alpine','node','/start.mjs'])
  activation.wait_health(container,'hub')
  forwarding['hub_port']=hub_port
  account=json.loads(docker(['exec',container,'node','--input-type=module','-e',"import {openStore} from '/hub-sso/store.mjs';const s=openStore(process.env.HUB_DB_PATH);const u=s.user('test-owner');console.log(JSON.stringify({id:u.id,username:u.username}));s.db.close();"]))
  account['owner_id']=owner_id
  with db(True) as c:c.execute('INSERT INTO hub_accounts VALUES(?,?)',(account['id'],owner_id))
  try:
   activation.check_sso(container,hub_origin,label_origin,account)
   access.check_admin(activation,container,hub_origin,label_origin,account)
  finally:
   if old_cert is None:os.environ.pop('SSL_CERT_FILE',None)
   else:os.environ['SSL_CERT_FILE']=old_cert
  remaining=docker(['exec',container,'node','--input-type=module','-e',"import {openStore} from '/hub-sso/store.mjs';const s=openStore(process.env.HUB_DB_PATH);console.log(s.db.prepare('SELECT count(*) AS n FROM sessions').get().n);s.db.close();"])
  assert remaining=='0'
  print('PASS: actual HUB + label adapter through trusted HTTPS, callback cookies, code exchange, mapped owner, separate scopes, shared logout and temporary session cleanup')
 finally:
  subprocess.run(['docker','rm','-f',container],capture_output=True)
  forwarding['label_client'].close()
  for server in servers:server.shutdown();server.server_close()
