"""Group existing work permissions into service tabs without changing account grants."""
import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

EXPECTED = {'public/work-access-ui.mjs': '18a3092ae437bcabdbb4389fb879870942198f68d222d88b11384dc5d25b1c8f', 'public/work-access.css': '15d454a749cc4b23cf2f7e5daf65dbbf53ef0a4e2e3c31b34309627f81d42566', 'public/admin-ui.mjs': '2e6ac81d53d8b998ca065b1975f5578b4aec859254b9a3ed661cf69e9ec76fef'}
CONTENTS = {'public/work-access-ui.mjs': "import {currentSession} from './account-ui.mjs';\nconst node=(tag,text)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;return n;};\nconst levels={none:'접근 불가',view:'조회',manage:'관리'};\nconst roles={brand:'브랜드',scm:'SCM',center:'센터',logistics:'물류사'};\nlet busy=false;\nasync function request(path,method='GET',data){\n const session=await currentSession();if(!session||session.user.role!=='master')throw Error('마스터 로그인이 필요합니다.');\n const response=await fetch('/api/admin/'+path,{method,headers:{...(data?{'Content-Type':'application/json'}:{}),'X-CSRF-Token':session.csrf},body:data?JSON.stringify(data):undefined});\n const result=await response.json();if(!response.ok)throw Error(result.error||'권한 요청을 처리하지 못했습니다.');return result;\n}\nconst native=(id,action,payload)=>request('users/'+encodeURIComponent(id)+'/work-access','POST',{action,...(payload?{payload}:{})});\nfunction select(items,label){const s=node('select');s.setAttribute('aria-label',label);for(const [value,text]of items){const o=node('option',text);o.value=value;s.append(o);}return s;}\nfunction field(label,control){const l=node('label'),title=node('span',label);l.className='work-access-field';l.append(title,control);return l;}\nasync function open(id,username){\n if(busy)return;busy=true;\n const d=node('dialog');d.className='work-access-dialog';d.setAttribute('aria-labelledby','work-access-title');\n const header=node('header');header.className='work-access-heading';const title=node('h2',username+' · 업무별 권한');title.id='work-access-title';\n const close=node('button','닫기');close.type='button';close.onclick=()=>d.close();header.append(title,close);\n const tabs=node('div');tabs.className='work-access-tabs';tabs.setAttribute('role','tablist');tabs.setAttribute('aria-label','업무 구분');\n const body=node('div');body.className='work-access-body';const shared=node('div');shared.hidden=true;\n const panels=new Map(),buttons=new Map();let selected='label';\n for(const [key,label]of [['label','라벨 관리'],['packing','패킹리스트'],['logistics','물류비 관리']]){\n  const b=node('button',label);b.type='button';b.id='work-tab-'+key;b.setAttribute('role','tab');b.setAttribute('aria-controls','work-panel-'+key);\n  const panel=node('section');panel.id='work-panel-'+key;panel.setAttribute('role','tabpanel');panel.setAttribute('aria-labelledby',b.id);panel.tabIndex=0;panel.append(node('p','불러오는 중…'));panels.set(key,panel);buttons.set(key,b);tabs.append(b);\n }\n const footer=node('footer');footer.className='work-access-footer';const nativeActions=node('div'),logisticsActions=node('div');\n const error=node('p');error.setAttribute('role','alert');const status=node('p');status.setAttribute('role','status');\n const reason=node('textarea');reason.rows=2;reason.maxLength=500;reason.placeholder='권한 변경 사유를 입력하세요.';\n const nativeSave=node('button','라벨·패킹 권한 저장');nativeSave.type='button';nativeSave.disabled=true;nativeActions.append(field('변경 사유',reason),nativeSave);\n const logisticsSave=node('button','물류비 권한 저장');logisticsSave.type='button';logisticsSave.disabled=true;logisticsActions.append(logisticsSave);\n footer.append(error,status,nativeActions,logisticsActions);body.append(shared,...panels.values());d.append(header,tabs,body,footer);document.body.append(d);\n d.addEventListener('close',()=>{d.remove();busy=false;},{once:true});\n function choose(key,focus=false){selected=key;for(const [id,b]of buttons){const on=id===key;b.setAttribute('aria-selected',String(on));b.tabIndex=on?0:-1;panels.get(id).hidden=!on;}shared.hidden=key==='logistics'||!shared.childElementCount;nativeActions.hidden=key==='logistics';logisticsActions.hidden=key!=='logistics';error.textContent='';status.textContent='';body.scrollTop=0;if(focus)buttons.get(key).focus();}\n for(const [key,b]of buttons){b.onclick=()=>choose(key);b.onkeydown=e=>{const keys=[...buttons.keys()],i=keys.indexOf(key);let next;if(e.key==='ArrowRight')next=keys[(i+1)%keys.length];if(e.key==='ArrowLeft')next=keys[(i+keys.length-1)%keys.length];if(e.key==='Home')next=keys[0];if(e.key==='End')next=keys.at(-1);if(next){e.preventDefault();choose(next,true);}};}\n choose('label');d.showModal();\n async function loadNative(){try{\n  const data=await native(id,'catalog');if(!d.open)return;\n  const linked=data.users.find(u=>u.id===data.linkedUserId),owner=!!linked?.owner,available=data.users.filter(u=>!u.owner&&(u.linkedHubId==null||u.linkedHubId===id));\n  const details=node('details');details.className='work-access-common';details.open=!linked;\n  const summary=node('summary','라벨·패킹 공통 계정 설정');details.append(summary,node('p','소속 회사·업무 역할과 계정 연결은 라벨 관리와 패킹리스트에 함께 적용됩니다. 물류비 권한은 별도 탭에서 설정합니다.'));\n  const local=select([['','새 업무 계정 만들기'],...available.map(u=>[u.id,u.name+' ('+u.email+')'])],'연결할 업무 계정');local.value=data.linkedUserId||'';local.disabled=!!data.linkedUserId||owner;\n  const company=select(data.companies.filter(c=>['brand','logistics'].includes(c.kind)).map(c=>[c.id,c.name]),'소속 회사');const role=select(Object.entries(roles),'업무 역할');\n  const active=node('input');active.type='checkbox';const manager=node('input');manager.type='checkbox';\n  details.append(field('업무 계정 연결',local),node('p','기존 업무 계정에 연결하면 해당 계정의 업무 내역과 회사 범위가 이어집니다. 아이디가 같아도 자동 연결하지 않습니다.'),field('소속 회사',company),field('업무 역할',role),field('업무 계정 사용',active),field('업무 총괄 (전체 메뉴 관리)',manager),node('p','업무 총괄은 라벨·패킹의 모든 메뉴를 관리합니다. 일부 메뉴만 허용하려면 해제하세요.'));\n  if(owner){details.replaceChildren(summary,node('p','기존 최고 관리자 계정입니다. 전체 권한과 소유권은 이 화면에서 변경할 수 없습니다.'));}\n  shared.append(details);shared.hidden=selected==='logistics';\n  const controls=new Map(),savedLevels=new Map();\n  for(const [key,label]of [['label','라벨 관리'],['packing','패킹리스트']]){const p=panels.get(key);p.replaceChildren(node('h3',label+' 권한'));if(key==='label')p.append(node('p','라벨 정보·재고, 이동 처리, 입고·발주 등 라벨 업무의 메뉴 권한입니다.'));else p.append(node('p','패킹리스트 작성과 제품 입고의 메뉴 권한입니다.'));const menuList=node('div');menuList.className='work-access-menus';p.append(menuList);\n   for(const [menu,text]of Object.entries(data.menus)){if((menu==='packing')!==(key==='packing'))continue;const labelText=menu==='costs'?'라벨 작업 비용 집계':text;const s=select(Object.entries(levels),labelText);controls.set(menu,s);menuList.append(field(labelText,s));}\n  }\n  function sync(){for(const [key,s]of controls){s.disabled=manager.checked||owner;s.value=manager.checked||owner?'manage':savedLevels.get(key)||'none';}}\n  function fill(){const user=data.users.find(u=>u.id===local.value)||linked;company.value=user?.company_id||company.options[0]?.value||'';role.value=user?.role||'brand';active.checked=user?!!user.active:true;manager.checked=!!user?.businessManager;for(const [key,s]of controls)savedLevels.set(key,user?.menus?.[key]||'none');sync();}\n  for(const [key,s]of controls)s.onchange=()=>savedLevels.set(key,s.value);\n  manager.onchange=sync;local.onchange=fill;fill();nativeSave.disabled=owner;\n  nativeSave.onclick=async()=>{\n   if(reason.value.trim().length<2){error.textContent='변경 사유를 입력하세요.';reason.focus();return;}\n   const selectedUser=data.users.find(u=>u.id===local.value),permissions={};for(const [key,value]of savedLevels)if(value!=='none')permissions[key]=value;\n   nativeSave.disabled=true;error.textContent='';status.textContent='저장 중…';\n   try{await native(id,'apply',{localUserId:local.value||null,expectedLinkedUserId:data.linkedUserId,expectedVersion:selectedUser?.version||'new',companyId:company.value,role:role.value,localActive:active.checked,businessManager:manager.checked,menus:permissions,reason:reason.value.trim()});status.textContent='라벨·패킹 권한을 저장했습니다. 업무에 다시 접속하면 적용됩니다.';for(const input of [...shared.querySelectorAll('input,select'),...panels.get('label').querySelectorAll('select'),...panels.get('packing').querySelectorAll('select')])input.disabled=true;reason.disabled=true;document.dispatchEvent(new Event('hub-work-access-saved'));}\n   catch(e){error.textContent=e.message;status.textContent='닫고 다시 불러오면 저장 결과를 확인할 수 있습니다.';nativeSave.disabled=false;}\n  };\n }catch(e){for(const key of ['label','packing'])panels.get(key).replaceChildren(node('p',e.message));}}\n async function loadLogistics(){try{\n  const data=await request('users');if(!d.open)return;const user=data.users.find(u=>u.id===id);if(!user)throw Error('계정을 찾을 수 없습니다.');const panel=panels.get('logistics');panel.replaceChildren(node('h3','물류비 관리 권한'),node('p','라벨 작업 비용 집계와 별도로 물류비 관리 서비스에 적용되는 권한입니다.'));\n  const level=select([['viewer','조회 전용'],['editor','입력 담당'],['admin','관리자']],'물류비 관리 권한');level.value=user.logisticsRole;level.disabled=user.role==='master';\n  panel.append(field('물류비 업무 역할',level),node('p','조회 전용: 자료 조회 / 입력 담당: 자료 입력·수정 / 관리자: 관리 기능 사용'));\n  if(user.role==='master')panel.append(node('p','허브 마스터 계정에는 물류비 관리자 권한이 적용됩니다.'));\n  else if(!user.active||!user.permissions.includes('logistics'))panel.append(node('p','현재 물류비 서비스에 접근할 수 없습니다. 계정 관리 목록에서 활성 상태와 물류비 접근 권한을 함께 확인하세요.'));\n  panel.append(node('p','세부 작업별 권한은 추가 연결 전이며, 현재는 위 역할 구분으로 적용됩니다.'));logisticsSave.disabled=user.role==='master';\n  logisticsSave.onclick=async()=>{logisticsSave.disabled=true;error.textContent='';status.textContent='저장 중…';try{const result=await request('users/'+encodeURIComponent(id),'PATCH',{logisticsRole:level.value});level.value=result.user.logisticsRole;status.textContent='물류비 권한을 저장했습니다.';document.dispatchEvent(new CustomEvent('hub-work-access-saved',{detail:{userId:id,logisticsRole:result.user.logisticsRole}}));}catch(e){error.textContent=e.message;}finally{logisticsSave.disabled=user.role==='master';}};\n }catch(e){panels.get('logistics').replaceChildren(node('p',e.message));}}\n await Promise.allSettled([loadNative(),loadLogistics()]);\n}\nfunction attach(){for(const row of document.querySelectorAll('#user-rows tr[data-user-id]')){if(row.querySelector('[data-work-access]'))continue;const b=node('button','세부 업무 권한');b.type='button';b.dataset.workAccess='';b.onclick=()=>open(row.dataset.userId,row.firstElementChild.textContent);row.lastElementChild.append(b);}}\nconst rows=document.querySelector('#user-rows');if(rows){new MutationObserver(attach).observe(rows,{childList:true,subtree:true});attach();}\n", 'public/work-access.css': '.work-access-dialog{width:min(860px,calc(100vw - 40px));max-height:calc(100dvh - 48px);box-sizing:border-box;border:1px solid #dce3ed;border-radius:18px;padding:0;color:#1c2935;overflow:hidden}.work-access-dialog[open]{display:flex;flex-direction:column}.work-access-dialog::backdrop{background:#17253566}.work-access-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;padding:22px 26px 16px;flex-shrink:0}.work-access-dialog h2{margin:0;font-size:21px}.work-access-dialog h3{margin:4px 0 12px;font-size:18px}.work-access-dialog p{line-height:1.6;color:#63748a;font-size:14px}.work-access-dialog [role=alert]{color:#9c3027}.work-access-tabs{display:flex;gap:6px;padding:0 26px 14px;border-bottom:1px solid #e2e8f0;flex-shrink:0}.work-access-dialog .work-access-tabs button{flex:1;background:#f4f6f9;color:#52657d;border-color:transparent}.work-access-dialog .work-access-tabs button[aria-selected=true]{background:#fff5c9;color:#392d00;border-color:#f1cf57;font-weight:700}.work-access-body{padding:20px 26px;overflow:auto;min-height:0;overscroll-behavior:contain}.work-access-dialog [hidden]{display:none!important}.work-access-common{border:1px solid #dde5ef;border-radius:10px;padding:14px 16px;margin-bottom:22px;background:#f8fafc}.work-access-common summary{font-weight:600;cursor:pointer}.work-access-field{display:flex;align-items:center;justify-content:space-between;gap:16px;margin:12px 0}.work-access-field select,.work-access-field textarea{min-width:180px;max-width:65%;box-sizing:border-box;padding:9px;border:1px solid #ccd7e4;border-radius:6px;background:#fff}.work-access-field textarea{width:65%}.work-access-menus{border-top:1px solid #e2e8f0;padding:4px 0}.work-access-dialog button{padding:10px 16px;border:1px solid #ccd7e4;border-radius:7px;background:white;cursor:pointer}.work-access-dialog button:disabled{cursor:default;opacity:.55}.work-access-dialog button:focus-visible,.work-access-dialog select:focus-visible,.work-access-common summary:focus-visible{outline:2px solid #be8c00;outline-offset:2px}.work-access-footer{padding:12px 26px 20px;border-top:1px solid #e2e8f0;background:#fff;flex-shrink:0}.work-access-footer p:empty{display:none}.work-access-footer>div>button{background:#ffcc23;border-color:#ffcc23;color:#1d2935;font-weight:600}[data-work-access]{display:block;margin-top:8px}@media(max-width:560px){.work-access-dialog{width:calc(100vw - 20px);max-height:calc(100dvh - 24px)}.work-access-heading{padding:16px}.work-access-dialog h2{font-size:17px}.work-access-tabs{padding:0 12px 12px;gap:4px}.work-access-dialog .work-access-tabs button{padding:10px 4px;font-size:13px}.work-access-body{padding:16px}.work-access-footer{padding:10px 16px 16px}.work-access-field{align-items:flex-start;flex-direction:column;gap:6px}.work-access-field select,.work-access-field textarea{width:100%;max-width:100%}.work-access-footer .work-access-field{margin:4px 0 8px}.work-access-common{padding:12px}}\n'}
ADMIN_ADDITION = '\n// Keep the account table consistent with changes saved from the logistics tab.\ndocument.addEventListener(\'hub-work-access-saved\',event=>{const detail=event.detail;if(!detail?.userId||!detail.logisticsRole)return;for(const row of document.querySelectorAll(\'#user-rows tr[data-user-id]\'))if(row.dataset.userId===detail.userId){const role=row.querySelector(\'select[aria-label$="물류비 세부 권한"]\');if(role)role.value=detail.logisticsRole;}});\n'


def run(command):
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError('Command failed: ' + ' '.join(command[:2]))
    return result.stdout


def render(root):
    originals = {name: (root / name).read_bytes() for name in EXPECTED}
    updated = {name: data.encode() for name, data in CONTENTS.items()}
    updated['public/admin-ui.mjs'] = originals['public/admin-ui.mjs'] + ADMIN_ADDITION.encode()
    if all(originals[name] == data for name, data in updated.items()):
        return originals, updated
    for name, expected in EXPECTED.items():
        if hashlib.sha256(originals[name]).hexdigest() != expected:
            raise RuntimeError('Unsupported source version: ' + name)
    return originals, updated


def install(root, contents, metadata):
    for name, data in contents.items():
        path = root / name
        temporary = path.with_name(path.name + '.groups-new')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
            st = metadata[name]
            os.chmod(temporary, st.st_mode & 0o777)
            os.chown(temporary, st.st_uid, st.st_gid)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-host', required=True)
    parser.add_argument('--backup-root', type=Path, required=True)
    parser.add_argument('--origin', required=True)
    args = parser.parse_args()
    if os.geteuid() != 0 or socket.gethostname() != args.expected_host:
        raise SystemExit('STOP: Run as root on the expected HUB server.')
    origin = urlsplit(args.origin)
    if origin.scheme != 'https' or not origin.hostname or origin.path or origin.query or origin.fragment or origin.username or origin.password:
        raise SystemExit('An exact HTTPS HUB origin is required.')
    ids = run(['docker', 'ps', '-q', '--filter', 'label=com.scm.work-hub=app']).split()
    if len(ids) != 1:
        raise RuntimeError('Expected one HUB container')
    info = json.loads(run(['docker', 'inspect', ids[0]]))[0]
    mounts = [m for m in info['Mounts'] if m['Destination'] == '/hub-sso']
    if len(mounts) != 1:
        raise RuntimeError('Expected one HUB source directory mount')
    root = Path(mounts[0]['Source'])
    # A repeated successful run is a no-op, not another appended event listener.
    current = {name: (root / name).read_bytes() for name in EXPECTED}
    already = all(current[name] == value.encode() for name, value in CONTENTS.items())
    if already and current['public/admin-ui.mjs'].endswith(ADMIN_ADDITION.encode()):
        print('ALREADY CURRENT: service permission tabs are installed.')
        return
    originals, updated = render(root)
    metadata = {name: (root / name).stat() for name in originals}
    recovery = Path(tempfile.mkdtemp(prefix='hub-permission-groups-', dir=args.backup_root))
    os.chmod(recovery, 0o700)
    for name in originals:
        destination = recovery / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / name, destination)
    shutil.copy2(__file__, recovery / 'update_work_access_groups.py')
    check = root / 'public/.work-access-groups-check.mjs'
    if check.exists():
        raise RuntimeError('A syntax-check file already exists')
    try:
        for name in ('public/work-access-ui.mjs', 'public/admin-ui.mjs'):
            fd = os.open(check, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(updated[name])
            try:
                run(['docker', 'exec', ids[0], 'node', '--check', '/hub-sso/public/.work-access-groups-check.mjs'])
            finally:
                check.unlink(missing_ok=True)
    finally:
        check.unlink(missing_ok=True)
    try:
        install(root, updated, metadata)
        for name, data in updated.items():
            route = '/' + name.removeprefix('public/')
            with urlopen(args.origin + route, timeout=15) as response:
                if response.status != 200 or response.read(262145) != data:
                    raise RuntimeError('Public UI verification failed: ' + route)
    except BaseException:
        install(root, originals, metadata)
        print('ROLLBACK COMPLETE: previous permission UI restored.')
        raise
    print('PASS: label, packing and logistics permission tabs deployed.')
    print('BACKUP:', recovery)
    print('No container restart, account grant or authentication change was required.')


if __name__ == '__main__':
    main()
