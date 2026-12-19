"""Bootstrap an explicitly selected HUB administrator using a hidden local prompt."""
import argparse
import getpass
import hashlib
import json
import os
import subprocess
import warnings
from pathlib import Path, PurePosixPath

NODE = r"""
import {readFileSync,mkdirSync,existsSync} from 'node:fs';
import {dirname,join} from 'node:path';
import {DatabaseSync,backup} from 'node:sqlite';
const data=JSON.parse(readFileSync(0,'utf8'));
const username=data.username.trim().toLowerCase();
if(username.length<3||username.length>100||!process.env.HUB_DB_PATH||!existsSync(process.env.HUB_DB_PATH))throw Error('Invalid account or HUB DB path');
let db=new DatabaseSync(process.env.HUB_DB_PATH,{readOnly:true});
const current=db.prepare("SELECT u.id,u.username,COALESCE(a.role,'member') AS role,COALESCE(a.active,1) AS active FROM users u LEFT JOIN account_controls a ON a.user_id=u.id WHERE u.username=?").get(username);
const masters=db.prepare("SELECT u.id,u.username FROM users u JOIN account_controls a ON a.user_id=u.id WHERE a.role='master' AND a.active=1").all();
if(data.operation==='check'){
 console.log(JSON.stringify({current:current||null,masters}));db.close();
}else{
 try{
  if(masters.some(user=>user.id!==current?.id))throw Error('A different active HUB master already exists; refusing to replace it');
  if(!current&&(typeof data.password!=='string'||data.password.length<12||data.password.length>128))throw Error('A new account requires a 12-128 character password');
  let snapshot=null;
  if(!(current?.active===1&&current?.role==='master')){
   const directory=join(dirname(process.env.HUB_DB_PATH),'backups');mkdirSync(directory,{recursive:true,mode:0o700});
   snapshot=join(directory,'hub-before-owner-'+Date.now()+'.sqlite');await backup(db,snapshot);
  }
  db.close();db=null;
  const {openStore,passwordHash}=await import(process.argv[1]);
  const store=openStore(process.env.HUB_DB_PATH);
  try{
   let user=store.user(username);
   if(!user)user=store.addUser(username,await passwordHash(data.password));
   store.ensureMaster(username);
   user=store.accounts().find(value=>value.id===user.id);
   if(!user?.active||user.role!=='master')throw Error('Master bootstrap did not complete');
   console.log(JSON.stringify({status:'HUB_ADMIN_READY',user:{id:user.id,username:user.username,role:user.role,active:user.active},backup:snapshot}));
  }finally{store.db.close();}
 }finally{if(db)db.close();}
}
"""

OWNER_QUERY = r"""
import json,os,sqlite3
from pathlib import Path
path=Path(os.environ.get('LABEL_DATA_DIR','/workspace/label-flow-data'))/'label.db'
with sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True) as db:
 db.row_factory=sqlite3.Row
 row=db.execute("SELECT u.id,u.email,u.name,u.company_id,u.role,u.active FROM users u JOIN settings s ON s.value=u.id WHERE s.key='owner_user_id'").fetchone()
 print(json.dumps(dict(row) if row else None))
"""


def docker_ids(arguments, cwd):
    values = subprocess.check_output(['docker', *arguments], cwd=cwd, text=True).split()
    if len(values) != 1:
        raise RuntimeError('Expected exactly one running container')
    return values[0]


def read_login_id():
    # Text update mode (r+) is buffered and requires seeking on some Python versions.
    with open('/dev/tty', 'w') as output, open('/dev/tty', 'r') as input_stream:
        if not input_stream.isatty() or not output.isatty():
            raise RuntimeError('An interactive SSH terminal is required')
        output.write('HUB login ID (new or existing, 3-100 characters): ')
        output.flush()
        value = input_stream.readline()
        if not value:
            raise RuntimeError('No HUB login ID was entered')
        return value.strip().lower()


def read_password_pair():
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        with open('/dev/tty', 'w') as output:
            if not output.isatty():
                raise RuntimeError('An interactive SSH terminal is required')
            password = getpass.getpass('New HUB password (12-128 characters, hidden): ', stream=output)
            confirmation = getpass.getpass('Repeat new HUB password (hidden): ', stream=output)
    return password, confirmation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--username')
    parser.add_argument('--label-owner-id', required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise RuntimeError('Run with sudo')
    root = Path('/opt/label-flow')
    hub = docker_ids(['ps','-q','--filter','label=com.scm.work-hub=app'],root)
    label = docker_ids(['compose','ps','-q','app'],root)
    owner = json.loads(subprocess.check_output(['docker','exec','-i',label,'python','-'],input=OWNER_QUERY,text=True))
    if not owner or owner['id']!=args.label_owner_id or not owner['active'] or owner['role']!='admin':
        raise RuntimeError('The selected account does not match the active label owner')
    if args.username:
        username=args.username.strip().lower()
    else:
        username=read_login_id()
    if not 3<=len(username)<=100:
        raise RuntimeError('The HUB login ID must be 3-100 characters')
    stage = Path((root/'deploy/hub-sso-stage-path').read_text().strip()).resolve()
    if stage.parent!=root/'releases' or not (stage/'.sso-checked').is_file() or not (stage/'label/.label-sso-checked').is_file():
        raise RuntimeError('Both staged applications must pass their checks first')
    info = json.loads(subprocess.check_output(['docker','inspect',hub],text=True))[0]
    env = dict(item.split('=',1) for item in info['Config']['Env'] if '=' in item)
    path = env.get('HUB_DB_PATH','')
    if not path.startswith('/'):
        raise RuntimeError('An absolute HUB_DB_PATH is required')
    mounts = [mount for mount in info['Mounts'] if mount.get('RW') and PurePosixPath(path).is_relative_to(PurePosixPath(mount['Destination']))]
    if len(mounts)!=1:
        raise RuntimeError('Cannot identify the existing HUB data mount')
    mount=mounts[0]
    if mount['Type']=='volume':
        source=mount.get('Name','')
    elif mount['Type']=='bind':
        source=mount['Source']
    else:
        raise RuntimeError('Unsupported HUB data mount')
    if not source or any(',' in value or '\n' in value for value in (source,mount['Destination'])):
        raise RuntimeError('Unsupported data mount path')
    for name in ('store.mjs','account-policy.mjs'):
        os.chmod(stage/name,0o644)
    command=['docker','run','-i','--rm','--network','none','--read-only',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--memory','256m',
        '--tmpfs','/tmp:rw,noexec,nosuid,size=16m',
        '--mount',f"type={mount['Type']},src={source},dst={mount['Destination']}",
        '--mount',f'type=bind,src={stage}/store.mjs,dst=/bootstrap/store.mjs,readonly',
        '--mount',f'type=bind,src={stage}/account-policy.mjs,dst=/bootstrap/account-policy.mjs,readonly',
        '-e','HUB_DB_PATH='+path]
    if info['Config'].get('User'):
        command+=['--user',info['Config']['User']]
    command+=['--entrypoint','node',info['Image'],'--input-type=module','-e',NODE,'file:///bootstrap/store.mjs']

    def invoke(payload):
        result=subprocess.run(command,input=json.dumps(payload),text=True,capture_output=True)
        if result.returncode:
            raise RuntimeError('HUB administrator setup failed: '+result.stderr.strip()[-1200:])
        return json.loads(result.stdout)

    check=invoke({'operation':'check','username':username})
    current=check['current']
    if any(user['id']!=(current or {}).get('id') for user in check['masters']):
        raise RuntimeError('A different active HUB administrator exists; no account was changed')
    payload={'operation':'setup','username':username}
    if current is None:
        # Fail rather than fall back to echoed input when a controlling terminal is missing.
        password, confirmation=read_password_pair()
        if password!=confirmation or not 12<=len(password)<=128:
            raise RuntimeError('Passwords must match and be 12-128 characters; no account was created')
        payload['password']=password
    else:
        print('Using the existing HUB account; its password is retained.',flush=True)
    result=invoke(payload)
    payload.clear()
    link={'hub':result['user'],'label_owner':owner,'hub_backup':result['backup']}
    destination=root/'deploy/hub-owner-link.json'
    descriptor=os.open(destination,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    with os.fdopen(descriptor,'w') as output:json.dump(link,output,ensure_ascii=False)
    os.chmod(destination,0o600)
    print('HUB_ADMIN_READY:',json.dumps(result['user']))
    print('LABEL_OWNER_SELECTED:',owner['id'])
    print('OWNER_LINK_PLAN:',destination)
    print('Application containers have not been restarted; SSO deployment remains pending.')


if __name__=='__main__':
    main()
