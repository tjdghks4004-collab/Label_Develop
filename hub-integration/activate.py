"""Activate verified HUB/label staging with backups, protocol checks and rollback."""
import argparse
import copy
import hashlib
import http.client
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError
from urllib.parse import quote, urlsplit
from urllib.request import Request, HTTPCookieProcessor, HTTPRedirectHandler, build_opener

ROOT = Path('/opt/label-flow')


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect('/var/run/docker.sock')


class Engine:
    def __init__(self):
        self.prefix = ''
        version = self.request('GET','/version')['ApiVersion']
        if not all(c in '0123456789.' for c in version):
            raise RuntimeError('Unexpected Docker API version')
        self.prefix = '/v'+version

    def request(self, method, path, body=None):
        connection=UnixHTTP('localhost',timeout=60)
        try:
            connection.request(method,self.prefix+path,body=json.dumps(body).encode() if body is not None else None,headers={'Content-Type':'application/json'})
            response=connection.getresponse()
            raw=response.read()
            if not 200<=response.status<300:
                details=diagnostic(raw.decode(errors='replace'))
                raise RuntimeError('Docker API '+method+' '+path.split('?')[0]+' returned '+str(response.status)+(' (private diagnostics: '+str(details)+')' if details else ''))
            return json.loads(raw) if raw else None
        finally:
            connection.close()

    def create(self,name,spec):
        return self.request('POST','/containers/create?name='+quote(name,safe=''),spec)['Id']


def diagnostic(text):
    directory=ROOT/'deploy'
    if not directory.is_dir():return None
    path=directory/'hub-sso-diagnostics.log'
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_APPEND,0o600)
    os.fchmod(descriptor,0o600)
    with os.fdopen(descriptor,'w') as stream:
        stream.write('\n'+time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())+'\n'+text[-16384:]+'\n')
    return path


def run(command, input=None, cwd=None):
    result=subprocess.run(command,input=input,text=True,capture_output=True,cwd=cwd)
    if result.returncode:
        # Do not expose Docker configuration, credentials or command input in errors.
        details=diagnostic(result.stderr)
        raise RuntimeError('Command failed: '+command[0]+' '+command[1]+(' (private diagnostics: '+str(details)+')' if details else ''))
    return result.stdout


def inspect(container):
    return json.loads(run(['docker','inspect',container]))[0]


def env_of(info):
    return dict(value.split('=',1) for value in info['Config'].get('Env',[]) if '=' in value)


def one_id(command):
    ids=run(command,cwd=ROOT).split()
    if len(ids)!=1:
        raise RuntimeError('Expected one running application container')
    return ids[0]


def origin(value):
    parsed=urlsplit(value)
    if parsed.scheme!='https' or not parsed.hostname or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise RuntimeError('An exact HTTPS origin without a trailing slash is required')
    return value


def spec_for(info, env_updates=None, mounts=None, command=None):
    spec=copy.deepcopy(info['Config'])
    if spec.get('Hostname') in (info['Id'],info['Id'][:12]):spec.pop('Hostname',None)
    spec['Image']=info['Image']
    updates=env_updates or {}
    spec['Env']=[value for value in info['Config'].get('Env',[]) if value.split('=',1)[0] not in updates]+[key+'='+value for key,value in updates.items()]
    if command is not None:
        spec['Cmd']=command
    host=copy.deepcopy(info['HostConfig'])
    if host.get('ContainerIDFile'):
        raise RuntimeError('ContainerIDFile configurations require manual migration')
    host.pop('Binds',None)
    host['AutoRemove']=False
    original={}
    for mount in info['Mounts']:
        kind=mount['Type']
        target=mount['Destination']
        if kind=='tmpfs':
            if target not in host.get('Tmpfs',{}):
                raise RuntimeError('Unsupported tmpfs configuration')
            continue
        if kind not in ('volume','bind'):
            raise RuntimeError('Unsupported application mount type')
        entry={'Type':kind,'Source':mount['Name'] if kind=='volume' else mount['Source'],'Target':target,'ReadOnly':not mount['RW']}
        if kind=='bind' and mount.get('Propagation'):
            entry['BindOptions']={'Propagation':mount['Propagation']}
        original[target]=entry
    for target,source in (mounts or {}).items():
        original[target]={'Type':'bind','Source':str(source),'Target':target,'ReadOnly':True}
    host['Mounts']=list(original.values())
    spec['HostConfig']=host
    networks=info['NetworkSettings']['Networks']
    if not networks or host.get('NetworkMode','').startswith('container:') or host.get('NetworkMode') in ('host','none'):
        raise RuntimeError('A named application network is required')
    endpoints={}
    for name,value in networks.items():
        if value.get('IPAMConfig'):raise RuntimeError('Static endpoint addressing requires manual migration')
        aliases=[alias for alias in value.get('Aliases',[]) or [] if alias not in (info['Id'],info['Id'][:12])]
        endpoints[name]={'Aliases':aliases}
    spec['NetworkingConfig']={'EndpointsConfig':endpoints}
    return spec


def replace(engine,info,spec,tag,state,state_path):
    name=info['Name'].lstrip('/')
    record={'name':name,'old_id':info['Id'],'old_name':name+'.before-sso-'+tag,'new_id':None}
    state['switches'].append(record)
    save(state_path,state)
    run(['docker','stop','--time','20',info['Id']])
    run(['docker','rename',info['Id'],record['old_name']])
    record['new_id']=engine.create(name,spec)
    save(state_path,state)
    run(['docker','start',record['new_id']])
    return record['new_id']


def save(path,data):
    temporary=path.with_suffix('.tmp')
    descriptor=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(descriptor,'w') as stream:json.dump(data,stream)
    os.replace(temporary,path)


def security_option(value):
    # Docker/Compose accept both name=value and name:value. Only the first
    # delimiter separates the option name; delimiters inside a value are data.
    offsets=[value.find(mark) for mark in (':','=') if mark in value]
    if offsets:
        split=min(offsets);name,payload=value[:split],value[split+1:]
    else:
        name,payload=value,None
    if name=='no-new-privileges':
        if payload is None or payload.lower() in ('1','t','true'):payload='true'
        elif payload.lower() in ('0','f','false'):payload='false'
    return name+':'+payload if payload is not None else name


def normalize_compose(model):
    """Normalize equivalent, set-valued security directives without weakening them.

    Compose can merge :true and =true spellings but rejects those equivalent
    options when its rendered JSON is reused. Canonicalize before deduplication.
    Command, entrypoint and other ordered arrays must never be deduplicated.
    """
    result=copy.deepcopy(model)
    for service in result.get('services',{}).values():
        for key in ('security_opt','cap_add','cap_drop'):
            values=service.get(key)
            if isinstance(values,list):
                if key=='security_opt':
                    values=[security_option(value) for value in values]
                    nnp={value for value in values if value.startswith('no-new-privileges:')}
                    if len(nnp)>1:raise RuntimeError('Conflicting no-new-privileges policy; refusing to change security settings')
                    # Preserve the last occurrence so a later option is never
                    # displaced by an equivalent earlier spelling.
                    service[key]=list(reversed(dict.fromkeys(reversed(values))))
                else:service[key]=list(dict.fromkeys(values))
    return result


def save_compose(path,model):
    """Serialize a complete Compose model with explicit list replacement.

    Re-merging a rendered model as an ordinary JSON override appends security
    sequences again. !override is supported by the target Compose 2.40.3 and
    also preserves the exact order of commands, healthchecks and volume lists.
    JSON-quoted scalars/flow sequences are valid YAML and avoid a YAML dependency.
    """
    def mapping(value,indent=0):
        lines=[]
        for key,item in value.items():
            head=' '*indent+json.dumps(key)+':'
            if isinstance(item,dict) and item:
                lines.append(head);lines.extend(mapping(item,indent+2))
            elif isinstance(item,list):
                lines.append(head+' !override '+json.dumps(item))
            else:
                lines.append(head+' '+json.dumps(item))
        return lines
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(descriptor,'w') as stream:stream.write('\n'.join(mapping(model))+'\n')


def compose_candidate(effective,label_mounts,config_target):
    result=normalize_compose(effective)
    app=result['services']['app']
    entries={item['target']:item for item in app.get('volumes',[])}
    for target,source in label_mounts.items():
        entries[target]={'type':'bind','source':str(source),'target':target,'read_only':True}
    app['volumes']=list(entries.values())
    app.setdefault('environment',{})['LABEL_HUB_CONFIG']=config_target
    # docker compose config already escapes literal dollars for a reusable model.
    return result


def wait_health(container,kind):
    if kind=='hub':
        command=['docker','exec',container,'node','-e',"fetch('http://127.0.0.1:'+(process.env.PORT||3000)+'/health').then(async r=>{if(!r.ok||(await r.json()).ok!==true)process.exit(1)}).catch(()=>process.exit(1))"]
    else:
        command=['docker','exec',container,'python','-c',"import json,urllib.request; r=urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=5); assert json.load(r)['status']=='ok'"]
    for _ in range(40):
        result=subprocess.run(command,capture_output=True,timeout=8)
        if result.returncode==0:return
        if not inspect(container)['State']['Running']:break
        time.sleep(.5)
    raise RuntimeError(kind+' health check failed')


HUB_TOOL = r"""
import {readFileSync} from 'node:fs';
import {DatabaseSync,backup} from 'node:sqlite';
const p=JSON.parse(readFileSync(0,'utf8'));
if(p.operation==='backup'){
 const d=new DatabaseSync(process.env.HUB_DB_PATH,{readOnly:true});
 const destination=process.env.HUB_DB_PATH+'.before-sso-'+Date.now()+'.sqlite';
 await backup(d,destination);d.close();console.log(JSON.stringify({path:destination}));
}else if(p.operation==='verify'){
 const d=new DatabaseSync(process.env.HUB_DB_PATH,{readOnly:true});
 const u=d.prepare("SELECT u.id,u.username FROM users u JOIN account_controls a ON a.user_id=u.id WHERE u.id=? AND a.role='master' AND a.active=1").get(p.id);
 d.close();if(!u||u.username!==p.username)throw Error('Selected HUB master changed');console.log(JSON.stringify(u));
}else{
 const {openStore,hash}=await import('file:///hub-sso/store.mjs');const s=openStore(process.env.HUB_DB_PATH);
 try{
  if(p.operation==='login'){
   const u=s.user(p.username);if(u?.id!==p.id||u.role!=='master'||u.active!==1)throw Error('Selected HUB master changed');
   const a=s.login(u);s.db.prepare('UPDATE sessions SET expires=? WHERE token=?').run(Date.now()+300000,hash(a.token));console.log(JSON.stringify({token:a.token}));
  }else{s.logout(p.token);console.log(JSON.stringify({ok:true}));}
 }finally{s.db.close();}
}
"""

LABEL_TOOL = r"""
import json,os,sqlite3,tempfile,uuid
from pathlib import Path
from datetime import datetime,timezone
p=json.loads(__import__('sys').stdin.readline())
path=Path(os.environ.get('LABEL_DATA_DIR','/workspace/label-flow-data'))/'label.db'
with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as c:
 c.row_factory=sqlite3.Row
 u=c.execute("SELECT u.* FROM users u JOIN settings s ON s.value=u.id WHERE s.key='owner_user_id'").fetchone()
 if not u or u['id']!=p['owner_id'] or not u['active'] or u['role']!='admin':raise RuntimeError('Selected label owner changed')
 if p['operation']=='backup':
  fd,destination=tempfile.mkstemp(prefix='.before-hub-sso-',suffix='.sqlite',dir=path.parent);os.close(fd)
  with sqlite3.connect(destination) as target:c.backup(target)
  print(json.dumps({'path':destination,'uid':os.geteuid(),'gid':os.getegid()}))
 elif p['operation']=='link':
  owner=dict(u)
if p['operation']=='link':
 from backend.hub_sso import SCHEMA
 with sqlite3.connect(path,timeout=15) as c:
  c.execute('PRAGMA foreign_keys=ON');c.execute('BEGIN IMMEDIATE')
  for statement in SCHEMA.split(';'):
   if statement.strip():c.execute(statement)
  rows=c.execute('SELECT hub_id,user_id FROM hub_accounts WHERE hub_id=? OR user_id=?',(p['hub_id'],owner['id'])).fetchall()
  if rows and rows!=[(p['hub_id'],owner['id'])]:raise RuntimeError('Account is already linked differently')
  if not rows:
   c.execute('INSERT INTO hub_accounts VALUES(?,?)',(p['hub_id'],owner['id']))
   c.execute('INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?)',(str(uuid.uuid4()),None,owner['company_id'],'HUB account linked',json.dumps({'hub_id':p['hub_id'],'hub_username':p['username'],'user_id':owner['id']}),owner['id'],owner['name']+' ('+owner['role']+')',datetime.now(timezone.utc).isoformat(),'{}'))
  c.commit()
 print(json.dumps({'ok':True}))
"""


def hub_tool(container,payload):
    return json.loads(run(['docker','exec','-i',container,'node','--input-type=module','-e',HUB_TOOL],input=json.dumps(payload)))


def label_tool(container,payload,adapter=None):
    # Feed executable code through -c, and payload only through stdin.
    code=LABEL_TOOL
    if adapter is not None:
        code="import types,sys; package=types.ModuleType('backend'); package.__path__=[]; sys.modules['backend']=package; module=types.ModuleType('backend.hub_sso'); exec("+repr(adapter)+",module.__dict__); sys.modules['backend.hub_sso']=module;\n"+code
    return json.loads(run(['docker','exec','-i',container,'python','-c',code],input=json.dumps(payload)+'\n'))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None


def http_status(opener,url,data=None,headers=None):
    request=Request(url,data=json.dumps(data).encode() if data is not None else None,headers=headers or {})
    try:
        with opener.open(request,timeout=15) as response:
            return response.status,response.read(65536),response.geturl()
    except HTTPError as error:
        return error.code,error.read(65536),error.geturl()


def check_sso(hub_id,hub_origin,label_origin,account):
    temporary=hub_tool(hub_id,{'operation':'login',**account})
    jar=http.cookiejar.CookieJar()
    cookie=http.cookiejar.Cookie(0,'hub_session',temporary['token'],None,False,urlsplit(hub_origin).hostname,False,False,'/',True,True,None,True,None,None,{'HttpOnly':None},False)
    jar.set_cookie(cookie)
    opener=build_opener(HTTPCookieProcessor(jar))
    try:
        status,_,url=http_status(opener,label_origin+'/auth/hub?module=label')
        if status!=200 or url!=label_origin+'/':raise RuntimeError('Label SSO callback check failed')
        status,_,_=http_status(opener,label_origin+'/api/hub-access?module=label')
        if status!=200:raise RuntimeError('Label access check failed')
        status,_,_=http_status(opener,label_origin+'/api/hub-access?module=packing')
        if status not in (401,403):raise RuntimeError('Separate packing grant check failed')
        status,_,url=http_status(opener,label_origin+'/auth/hub?module=packing')
        if status!=200 or url!=label_origin+'/packing':raise RuntimeError('Packing SSO callback check failed')
        status,body,_=http_status(opener,label_origin+'/api/me')
        user=json.loads(body)
        if status!=200 or user['user']['id']!=account['owner_id']:raise RuntimeError('Mapped identity check failed')
        for module in ('label','packing'):
            if http_status(opener,label_origin+'/api/hub-access?module='+module)[0]!=200:raise RuntimeError('Service grant preservation failed')
        status,_,_=http_status(opener,label_origin+'/api/logout',{}, {'Origin':label_origin,'Content-Type':'application/json','X-CSRF-Token':user['csrf']})
        if status!=200:raise RuntimeError('Common logout check failed')
        if http_status(opener,hub_origin+'/api/session')[0]!=401:raise RuntimeError('HUB logout revocation check failed')
        direct=build_opener(NoRedirect())
        if http_status(direct,label_origin+'/api/state')[0]!=401:raise RuntimeError('Direct unauthenticated API check failed')
        print('PASS: real HTTPS SSO, both service grants, mapped owner, direct API denial and common logout',flush=True)
    finally:
        hub_tool(hub_id,{'operation':'logout','token':temporary['token']})


def restore(engine,state,recovery):
    errors=[]
    original=recovery/'compose.override.original'
    if 'hub_env_existed' in state:
        if state['hub_env_existed']:shutil.copy2(recovery/'hub-sso.env.original',ROOT/'deploy/hub-sso.env')
        else:(ROOT/'deploy/hub-sso.env').unlink(missing_ok=True)
    if state['override_existed']:
        shutil.copy2(original,ROOT/'compose.override.yaml')
    else:
        (ROOT/'compose.override.yaml').unlink(missing_ok=True)
    for item in reversed(state.get('switches',[])):
        try:
            if item.get('new_id'):
                subprocess.run(['docker','stop','--time','10',item['new_id']],capture_output=True)
                subprocess.run(['docker','rm',item['new_id']],capture_output=True)
            result=subprocess.run(['docker','inspect',item['old_id']],capture_output=True,text=True)
            if result.returncode==0:
                old=json.loads(result.stdout)[0]
                if old['Name'].lstrip('/')!=item['name']:run(['docker','rename',item['old_id'],item['name']])
                if not old['State']['Running']:run(['docker','start',item['old_id']])
            else:
                info=state['hub'] if item['name']==state['hub']['Name'].lstrip('/') else state['label']
                restored=engine.create(item['name'],spec_for(info))
                run(['docker','start',restored])
                item['old_id']=restored
        except Exception:
            errors.append(item['name'])
    if errors:raise RuntimeError('Automatic rollback incomplete for: '+', '.join(errors))
    for kind in ('hub','label'):
        item=state[kind]
        if any(value['name']==item['Name'].lstrip('/') for value in state.get('switches',[])):
            wait_health(item['Name'].lstrip('/'),kind)
    state['rolled_back']=True
    save(recovery/'state.json',state)
    print('ROLLBACK COMPLETE: previous source/config restored; business databases were not replaced.',flush=True)


def activate(label_origin):
    label_origin=origin(label_origin)
    stage=Path((ROOT/'deploy/hub-sso-stage-path').read_text().strip()).resolve()
    label=Path((ROOT/'deploy/label-sso-stage-path').read_text().strip()).resolve()
    if stage.parent!=ROOT/'releases' or label!=stage/'label' or not (stage/'.sso-checked').is_file() or not (label/'.label-sso-checked').is_file():
        raise RuntimeError('Verified staging is required')
    manifests={
        'server.mjs':'940e4f3b4360228196f0e473bc5f2032c29f4b3276d2828adf2e00a270c07cac',
        'store.mjs':'43cb4e5dabd98f23f29368e117658ce2d151962b3ea554d120ca62bd3563c1ac',
        'account-policy.mjs':'f0eb06e2d68e8d7be475de2a2a6ee7a1d696f1d7663820e592c51a1ec06d9604',
        'public/login.mjs':'0a574a78c58d14f018b4fe65007924d7b1ad15cf737682cce89b77ff7e9c3348',
        'public/admin-ui.mjs':'eedab231da7d5eedeb9c5a4e95d349bde8ebe70dddf0d07779e1cade1a1e5cd6',
        'public/admin.html':'26c93bcb416ea8bfe8d38cc4bdba137895c41af64d2864959d78a0ba9fe10e90',
        'label/backend/hub_sso.py':'170842014c63ed77dbf58741ea7ef8e5a54129f659335e79ebacdf701e5805e3',
    }
    for name,digest in manifests.items():
        if hashlib.sha256((stage/name).read_bytes()).hexdigest()!=digest:
            raise RuntimeError('Staged source differs from the tested release: '+name)
    plan=json.loads((ROOT/'deploy/hub-owner-link.json').read_text())
    hub_id=one_id(['docker','ps','-q','--filter','label=com.scm.work-hub=app'])
    label_id=one_id(['docker','compose','ps','-q','app'])
    hub,label_info=inspect(hub_id),inspect(label_id)
    if (ROOT/'deploy/hub-sso-active.json').exists():
        raise RuntimeError('An activation record exists; inspect the active release before rerunning')
    source=json.loads((label/'.source-version.json').read_text())
    if source['container']!=label_id or source['image']!=label_info['Image']:
        raise RuntimeError('The active label container changed after staging')
    check_source="import hashlib,json; from pathlib import Path; names="+repr(list(source['files']))+"; print(json.dumps({n:hashlib.sha256((Path('/app')/n).read_bytes()).hexdigest() for n in names}))"
    if json.loads(run(['docker','exec',label_id,'python','-c',check_source]))!=source['files']:
        raise RuntimeError('The live label source changed after staging')
    get_text="import json; from pathlib import Path; names="+repr(list(source['files']))+"; print(json.dumps({n:(Path('/app')/n).read_text() for n in names}))"
    original_text=json.loads(run(['docker','exec',label_id,'python','-c',get_text]))
    expected_main=original_text['backend/main.py']+'\n# HUB authentication adapter v1\nfrom backend.hub_sso import install as install_hub_sso\ninstall_hub_sso(app, globals())\n'
    if (label/'backend/main.py').read_text()!=expected_main:
        raise RuntimeError('The staged label entry point differs from the checked adapter insertion')
    for name in ('index.html','packing.html'):
        expected=original_text['web/'+name].replace('</title>','</title><script src="/hub-sso.js"></script>',1)
        if (label/'web'/name).read_text()!=expected:
            raise RuntimeError('The staged HTML differs from the checked adapter insertion')
    hub_env=env_of(hub)
    hub_origin=origin(hub_env.get('PUBLIC_ORIGIN',''))
    label_env=env_of(label_info)
    if label_env.get('LABEL_PUBLIC_ORIGIN') and label_env['LABEL_PUBLIC_ORIGIN']!=label_origin:
        raise RuntimeError('Label origin differs from the configured production origin')
    hub_tool(hub_id,{'operation':'verify','id':plan['hub']['id'],'username':plan['hub']['username']})
    account={'id':plan['hub']['id'],'username':plan['hub']['username'],'owner_id':plan['label_owner']['id']}
    engine=Engine()
    effective=normalize_compose(json.loads(run(['docker','compose','config','--format','json'],cwd=ROOT)))
    if not isinstance(effective['services']['app'].get('volumes',[]),list):raise RuntimeError('Unexpected Compose volume configuration')
    recovery=Path(tempfile.mkdtemp(prefix='hub-sso-switch-',dir=ROOT/'source-backups'))
    shutil.copy2(__file__,recovery/'activate.py')
    state={'hub':hub,'label':label_info,'switches':[],'override_existed':(ROOT/'compose.override.yaml').exists(),'hub_env_existed':(ROOT/'deploy/hub-sso.env').exists(),'completed':False}
    save(recovery/'state.json',state)
    if state['override_existed']:shutil.copy2(ROOT/'compose.override.yaml',recovery/'compose.override.original')
    if state['hub_env_existed']:shutil.copy2(ROOT/'deploy/hub-sso.env',recovery/'hub-sso.env.original')
    hb=hub_tool(hub_id,{'operation':'backup'})
    lb=label_tool(label_id,{'operation':'backup','owner_id':account['owner_id']})
    for container,result,name in ((hub_id,hb,'hub.sqlite'),(label_id,lb,'label.sqlite')):
        run(['docker','cp',container+':'+result['path'],str(recovery/name)])
        import sqlite3
        with sqlite3.connect((recovery/name).resolve().as_uri()+'?mode=ro',uri=True) as database:
            if database.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:raise RuntimeError('Database backup check failed')
    print('BACKUPS VERIFIED:',recovery,flush=True)
    private_root=ROOT/'deploy/hub-sso-private';private_root.mkdir(mode=0o700,exist_ok=True);os.chmod(private_root,0o700)
    private=private_root/recovery.name;private.mkdir(mode=0o700)
    secrets_by_module={key:secrets.token_hex(32) for key in ('label','packing')}
    clients=json.loads(hub_env.get('HUB_SSO_CLIENTS') or '{}')
    if not isinstance(clients,dict):raise RuntimeError('HUB_SSO_CLIENTS must be a JSON object')
    for key,value in secrets_by_module.items():clients[key]={'secret':value,'callback':label_origin+'/auth/hub/callback'}
    config=private/'label.json'
    config.write_text(json.dumps({'origin':hub_origin,'clients':secrets_by_module}))
    os.chown(config,lb['uid'],lb['gid']);os.chmod(config,0o400)
    hub_setting=json.dumps(clients,separators=(',',':'))
    save(private/'hub-settings.json',{'HUB_SSO_CLIENTS':hub_setting})
    for name in ('server.mjs','store.mjs','account-policy.mjs','admin.mjs','package.json'):
        os.chmod(stage/name,0o644)
    os.chmod(stage,0o755)
    for path in (stage/'public').rglob('*'):os.chmod(path,0o755 if path.is_dir() else 0o644)
    os.chmod(stage/'public',0o755)
    label_mounts={
        '/app/backend/main.py':label/'backend/main.py',
        '/app/backend/hub_sso.py':label/'backend/hub_sso.py',
        '/app/web/index.html':label/'web/index.html',
        '/app/web/packing.html':label/'web/packing.html',
        '/run/scm-hub-sso.json':config,
    }
    for path in label_mounts.values():
        if path!=config:os.chmod(path,0o644)
    candidate=compose_candidate(effective,label_mounts,'/run/scm-hub-sso.json')
    candidate_file=recovery/'compose.override.candidate.yaml';save_compose(candidate_file,candidate)
    combined=normalize_compose(json.loads(run(['docker','compose','-f',str(ROOT/'compose.yaml'),'-f',str(candidate_file),'config','--format','json'],cwd=ROOT)))
    for name in effective['services']:
        if name!='app' and combined['services'][name]!=effective['services'][name]:raise RuntimeError('Compose validation would change an unrelated service')
    compiled_mounts={entry['target']:entry for entry in combined['services']['app'].get('volumes',[])}
    for target,path in label_mounts.items():
        entry=compiled_mounts.get(target,{})
        if entry.get('type')!='bind' or entry.get('source')!=str(path) or entry.get('read_only') is not True:
            raise RuntimeError('Compose did not preserve an SSO mount')
    old_app=copy.deepcopy(effective['services']['app']);new_app=copy.deepcopy(combined['services']['app'])
    old_app.pop('volumes',None);new_app.pop('volumes',None)
    new_app.get('environment',{}).pop('LABEL_HUB_CONFIG',None)
    if old_app!=new_app:raise RuntimeError('Compose validation changed unrelated label settings')
    hub_spec=spec_for(hub,{'HUB_SSO_CLIENTS':hub_setting},{'/hub-sso':stage},['node','/hub-sso/server.mjs'])
    label_spec=spec_for(label_info,{'LABEL_HUB_CONFIG':'/run/scm-hub-sso.json'},label_mounts)
    save(recovery/'hub-new.json',hub_spec);save(recovery/'label-new.json',label_spec)
    changed=False
    try:
        # Explicit mapping only; never derive it from a matching email.
        label_tool(label_id,{'operation':'link','owner_id':account['owner_id'],'hub_id':account['id'],'username':account['username']},(label/'backend/hub_sso.py').read_text())
        changed=True
        shutil.copy2(candidate_file,ROOT/'compose.override.yaml')
        print('SWITCHING HUB...',flush=True)
        new_hub=replace(engine,hub,hub_spec,recovery.name,state,recovery/'state.json')
        wait_health(new_hub,'hub')
        print('SWITCHING LABEL/PACKING...',flush=True)
        new_label=replace(engine,label_info,label_spec,recovery.name,state,recovery/'state.json')
        wait_health(new_label,'label')
        check_sso(new_hub,hub_origin,label_origin,account)
        descriptor=os.open(ROOT/'deploy/hub-sso.env',os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
        with os.fdopen(descriptor,'w') as stream:stream.write('HUB_SSO_CLIENTS='+hub_setting+'\n')
        os.chmod(ROOT/'deploy/hub-sso.env',0o600)
        state['completed']=True;save(recovery/'state.json',state)
        save(ROOT/'deploy/hub-sso-active.json',{'hub':new_hub,'label':new_label,'recovery':str(recovery),'hub_origin':hub_origin,'label_origin':label_origin,'username':account['username']})
        for item in state['switches']:
            # Remove stopped duplicates so future Compose operations see one service instance.
            subprocess.run(['docker','rm',item['old_id']],capture_output=True)
        print('SSO ACTIVE:',hub_origin,flush=True)
        print('HUB LOGIN ID:',account['username'],flush=True)
        print('For future HUB updates: HUB_SSO_ENV_FILE='+str(ROOT/'deploy/hub-sso.env'),flush=True)
        print('RECOVERY:',recovery,flush=True)
        print('This activation covers HUB, label and packing. Logistics remains a separate deployment.',flush=True)
    except BaseException:
        if changed:
            restore(engine,state,recovery)
            (ROOT/'deploy/hub-sso-active.json').unlink(missing_ok=True)
        raise


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--label-origin');parser.add_argument('--rollback',type=Path)
    args=parser.parse_args()
    if os.geteuid()!=0:raise RuntimeError('Run with sudo')
    def interrupted(*unused):raise InterruptedError('Activation interrupted')
    signal.signal(signal.SIGTERM,interrupted)
    signal.signal(signal.SIGHUP,interrupted)
    if args.rollback:
        recovery=args.rollback.resolve()
        if recovery.parent!=ROOT/'source-backups':raise RuntimeError('Unexpected recovery folder')
        state=json.loads((recovery/'state.json').read_text())
        restore(Engine(),state,recovery)
        (ROOT/'deploy/hub-sso-active.json').unlink(missing_ok=True)
    elif args.label_origin:activate(args.label_origin)
    else:parser.error('--label-origin or --rollback is required')


if __name__=='__main__':main()
