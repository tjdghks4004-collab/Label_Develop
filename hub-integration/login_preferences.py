"""Install optional remembered username and bounded persistent login on a mounted HUB release."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from urllib.request import urlopen

LOGIN_JS = "import {currentSession,renderAccount} from './account-ui.mjs';\nconst $=selector=>document.querySelector(selector);\nlet register=false;\nconst usernameKey='scm-hub-remembered-username';\nconst usernameInput=$('#login-username');\nconst rememberUsername=$('#remember-username');\nconst rememberLogin=$('#remember-login');\nfunction storageUnavailable(){rememberUsername.checked=false;rememberUsername.disabled=true;$('#remember-notice').hidden=false;}\ntry{\n  const saved=localStorage.getItem(usernameKey);\n  if(saved&&saved.length>=3&&saved.length<=100){usernameInput.value=saved;rememberUsername.checked=true;}\n}catch{storageUnavailable();}\nrememberUsername.addEventListener('change',()=>{if(!rememberUsername.checked)try{localStorage.removeItem(usernameKey);}catch{storageUnavailable();}});\nconst target=new URLSearchParams(location.search).get('returnTo')||'/';\nconst returnTo=['/','/checklist','/admin','/launch/label','/launch/packing','/launch/logistics','/launch/checklist'].includes(target)||/^\\/sso\\/authorize\\?module=(label|packing|logistics)&state=[a-f0-9]{64}$/.test(target)?target:'/';\ntry{const session=await currentSession();renderAccount(session);if(session)location.replace(returnTo);}catch(error){$('#login-error').textContent=error.message;}\n$('#login-switch').onclick=()=>{\n  register=!register;\n  $('#login-title').textContent=register?'계정 만들기':'로그인';\n  $('#login-submit').textContent=register?'계정 만들기':'로그인';\n  $('#login-switch').textContent=register?'로그인으로 돌아가기':'계정 만들기';\n  $('#login-password').autocomplete=register?'new-password':'current-password';\n  $('#login-options').hidden=register;\n  $('#login-error').textContent='';\n};\n$('#login-form').onsubmit=async event=>{\n  event.preventDefault();$('#login-submit').disabled=true;$('#login-error').textContent='';\n  try{\n    const payload={username:usernameInput.value,password:$('#login-password').value,remember:!register&&rememberLogin.checked};\n    const response=await fetch(register?'/api/register':'/api/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});\n    const data=await response.json();if(!response.ok)throw Error(data.error);\n    if(!register&&!rememberUsername.disabled)try{\n      if(rememberUsername.checked)localStorage.setItem(usernameKey,data.user.username);\n      else localStorage.removeItem(usernameKey);\n    }catch{storageUnavailable();}\n    $('#login-password').value='';\n    location.replace(register&&!data.user.permissions.length?'/':returnTo);\n  }catch(error){$('#login-error').textContent=error.message;}\n  finally{$('#login-submit').disabled=false;}\n};\n"
OPTIONS_HTML = '<div id="login-options" class="login-options"><label class="login-option"><input id="remember-username" type="checkbox">아이디 저장</label><label class="login-option"><input id="remember-login" type="checkbox">로그인 유지 (7일)</label><p id="remember-notice" hidden>이 브라우저에서는 아이디 저장을 사용할 수 없습니다.</p></div>\n'
OPTIONS_CSS = '/* HUB login preferences v1 */\nbody:has(#login-form) .account-login .login-options { display:flex; flex-wrap:wrap; align-items:center; gap:8px 22px; margin:16px 0 8px; }\nbody:has(#login-form) .account-login label.login-option { display:inline-flex; align-items:center; gap:8px; margin:0; min-height:32px; font-size:12px; color:#657485; cursor:pointer; }\nbody:has(#login-form) .account-login .login-option input[type=checkbox] { display:inline-block; width:16px; height:16px; margin:0; padding:0; accent-color:#eeb300; }\nbody:has(#login-form) #remember-notice { flex-basis:100%; margin:0; color:#81909f; font-size:11px; }\n'
PROBE = "import assert from 'node:assert/strict';\nimport {randomBytes} from 'node:crypto';\nimport {createApp} from 'file:///hub-sso/server.mjs';\nconst app=createApp({dbPath:':memory:',secureCookies:false,publicOrigin:'http://preferences-check.invalid',ssoClients:{}});\nawait new Promise(resolve=>app.listen(0,'127.0.0.1',resolve));\nconst base='http://127.0.0.1:'+app.address().port,password=randomBytes(24).toString('hex');\nconst post=(path,payload)=>fetch(base+'/api/'+path,{method:'POST',headers:{Origin:'http://preferences-check.invalid','Content-Type':'application/json'},body:JSON.stringify(payload)});\ntry{\n const registered=await post('register',{username:'temporary-preferences-check',password,remember:false});\n assert.equal(registered.status,200);assert.doesNotMatch(registered.headers.get('set-cookie'),/Max-Age|Expires/);\n const remembered=await post('login',{username:'temporary-preferences-check',password,remember:true});\n assert.equal(remembered.status,200);assert.match(remembered.headers.get('set-cookie'),/Max-Age=604800/);assert.match(remembered.headers.get('set-cookie'),/HttpOnly/);\n const temporary=await post('login',{username:'temporary-preferences-check',password,remember:false});\n assert.equal(temporary.status,200);assert.doesNotMatch(temporary.headers.get('set-cookie'),/Max-Age|Expires/);\n const invalid=await post('login',{username:'temporary-preferences-check',password,remember:'yes'});assert.equal(invalid.status,400);\n console.log('PASS: isolated cookie persistence and login option validation');\n}finally{await new Promise(resolve=>app.close(resolve));}\n"


def render_updates(root):
    names=('server.mjs','store.mjs','public/login.mjs','public/login.html','public/style.css')
    originals={name:(root/name).read_bytes() for name in names}
    expected={'server.mjs':'6d42c8632beef8c9bb908f424929a2c15a7bd6c1852e3ee0fd983abf46e755ba',
              'store.mjs':'43cb4e5dabd98f23f29368e117658ce2d151962b3ea554d120ca62bd3563c1ac',
              'public/login.mjs':'0a574a78c58d14f018b4fe65007924d7b1ad15cf737682cce89b77ff7e9c3348',
              'public/login.html':'3523c2311a1e01707726d53e4bf108c68bf8c155154f0078e1c2826f305cd0fb'}
    for name,digest in expected.items():
        if hashlib.sha256(originals[name]).hexdigest()!=digest:
            raise RuntimeError('Unexpected HUB version: '+name+'; no files were changed')
    server=originals['server.mjs'].decode()
    server=server.replace("Path=/; Max-Age=${maxAge}${secureCookies?'; Secure':''}","Path=/${maxAge==null?'':'; Max-Age='+maxAge}${secureCookies?'; Secure':''}")
    server=server.replace("!['username','password'].includes(key)","!['username','password','remember'].includes(key)")
    server=server.replace('          let user;',"          if(data.remember!==undefined&&typeof data.remember!=='boolean')throw problem(400,'로그인 유지 항목을 확인하세요.');\n          let user;")
    server=server.replace('          const login=store.login(user);setCookie(login.token,7*86400);','          const lifetime=data.remember===false?8*3600:7*86400;\n          const login=store.login(user,{durationMs:lifetime*1000});setCookie(login.token,data.remember===false?null:lifetime);')
    store=originals['store.mjs'].decode()
    store=store.replace('    login(user) {',"    login(user,{durationMs=7*86400000}={}) {\n      if(!Number.isSafeInteger(durationMs)||durationMs<=0||durationMs>7*86400000)throw Error('Invalid session duration');")
    store=store.replace('user.id,csrf,now+7*86400000);','user.id,csrf,now+durationMs);')
    html=originals['public/login.html'].decode()
    anchor='<button id="login-submit"'
    if html.count(anchor)!=1:raise RuntimeError('Unexpected login form')
    html=html.replace(anchor,OPTIONS_HTML.rstrip()+anchor)
    style=originals['public/style.css'].decode()
    if '/* HUB login preferences v1 */' in style:raise RuntimeError('Login preferences already exist')
    return originals,{'server.mjs':server.encode(),'store.mjs':store.encode(),'public/login.mjs':LOGIN_JS.encode(),
                      'public/login.html':html.encode(),'public/style.css':(style+'\n'+OPTIONS_CSS).encode()}


def run(command):
    result=subprocess.run(command,capture_output=True,text=True)
    if result.returncode:raise RuntimeError('Command failed: '+' '.join(command[:2]))
    return result.stdout


def install(root,contents,metadata):
    for name,data in contents.items():
        target=root/name;temporary=target.with_name(target.name+'.preferences-new')
        temporary.write_bytes(data)
        st=metadata[name];os.chmod(temporary,st.st_mode&0o777);os.chown(temporary,st.st_uid,st.st_gid)
        os.replace(temporary,target)


def wait_health(container):
    script="fetch('http://127.0.0.1:'+(process.env.PORT||3000)+'/health',{signal:AbortSignal.timeout(2000)}).then(async r=>{if(!r.ok||(await r.json()).ok!==true)process.exit(1)}).catch(()=>process.exit(1))"
    for attempt in range(30):
        result=subprocess.run(['docker','exec',container,'node','-e',script],capture_output=True,timeout=5)
        if result.returncode==0:return
        time.sleep(.3)
    raise RuntimeError('HUB health check failed')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-host',required=True)
    parser.add_argument('--backup-root',type=Path,required=True)
    parser.add_argument('--origin',required=True)
    args=parser.parse_args()
    if os.geteuid()!=0 or socket.gethostname()!=args.expected_host:
        raise SystemExit('STOP: Run as root on the expected HUB host.')
    def interrupted(*unused):raise InterruptedError('Login preferences deployment interrupted')
    signal.signal(signal.SIGTERM,interrupted);signal.signal(signal.SIGHUP,interrupted)
    ids=run(['docker','ps','-q','--filter','label=com.scm.work-hub=app']).split()
    if len(ids)!=1:raise RuntimeError('Expected one HUB container')
    info=json.loads(run(['docker','inspect',ids[0]]))[0]
    mounts=[mount for mount in info['Mounts'] if mount['Destination']=='/hub-sso']
    if len(mounts)!=1:raise RuntimeError('Unexpected HUB release mount')
    root=Path(mounts[0]['Source'])
    originals,updated=render_updates(root)
    metadata={name:(root/name).stat() for name in originals}
    recovery=Path(tempfile.mkdtemp(prefix='hub-login-preferences-',dir=args.backup_root));os.chmod(recovery,0o700)
    for name in originals:
        target=recovery/name;target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(root/name,target)
    shutil.copy2(__file__,recovery/'login_preferences.py')
    check=root/'public/.preferences-check.mjs'
    if check.exists():raise RuntimeError('Syntax check file already exists')
    try:
        for name in ('server.mjs','store.mjs','public/login.mjs'):
            check.write_bytes(updated[name]);check.chmod(0o644)
            run(['docker','exec',ids[0],'node','--check','/hub-sso/public/.preferences-check.mjs'])
    finally:check.unlink(missing_ok=True)
    try:
        install(root,{name:updated[name] for name in ('server.mjs','store.mjs')},metadata)
        run(['docker','restart',ids[0]])
        wait_health(ids[0])
        run(['docker','exec',ids[0],'node','--input-type=module','-e',PROBE])
        install(root,{name:data for name,data in updated.items() if name.startswith('public/')},metadata)
        for route,marker in (('/login',b'remember-username'),('/login.mjs',b'scm-hub-remembered-username'),('/style.css',b'HUB login preferences v1')):
            with urlopen(args.origin+route,timeout=15) as response:
                if response.status!=200 or marker not in response.read():raise RuntimeError('Login UI verification failed')
    except BaseException:
        install(root,originals,metadata)
        run(['docker','restart',ids[0]])
        wait_health(ids[0])
        print('ROLLBACK COMPLETE: previous source and login UI restored; database was not replaced.')
        raise
    print('PASS: optional remembered username and 7-day login enabled.')
    print('BACKUP:',recovery)
    print('Passwords are not stored in browser storage. Existing accounts and business data were preserved.')


if __name__=='__main__':main()
