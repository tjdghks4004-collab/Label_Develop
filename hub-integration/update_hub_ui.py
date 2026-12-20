"""Apply the card login and native whole-card navigation to a staged HUB UI.

Only public UI assets are changed. No account, client key, or DB is read.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
from urllib.request import urlopen

INTRO = '<div class="login-shell"><section class="login-intro" aria-label="SCM WORK 소개"><a class="brand" href="/"><span class="brand-mark" aria-hidden="true"></span><span>SCM WORK</span></a><div><p class="login-eyebrow">SCM WORKSPACE</p><h2>업무의 시작을<br>한 곳에서.</h2><p class="login-summary">라벨 관리부터 패킹리스트, 물류비와 체크리스트까지.<br>하나의 계정으로 필요한 업무에 접속하세요.</p></div><p class="login-caption">매일의 SCM 업무를 연결하는 워크스페이스</p></section>\n'
CARDS = "  for (const module of active) {\n    const accessible = !!account && allowed(account, module.id);\n    const card = accessible ? systemLink(module, 'module-card module-link', '') : element('article', 'module-card module-locked');\n    card.replaceChildren();\n    if (!accessible) card.setAttribute('aria-disabled', 'true');\n    const top = element('div', 'module-top');\n    const mark = element('span', 'module-icon');\n    mark.append(icon(module.id));\n    top.append(mark, element('h3', '', module.name));\n    const footer = element('div', 'card-footer');\n    footer.append(element('span', '', accessible ? '바로가기' : '권한 없음'));\n    if (accessible) { const arrow = element('span', 'card-arrow', '↗'); arrow.setAttribute('aria-hidden', 'true'); footer.append(arrow); }\n    card.append(top, element('p', 'module-description', module.description), footer);\n    grid.append(card);\n  }\n"
CSS = "/* HUB card login and whole-card navigation v1 */\nbody:has(#modules) { background:#f5f7fa; }\nbody:has(#modules) .workspace { padding-inline:28px; }\nbody:has(#modules) #main { max-width:none; min-height:calc(100svh - 56px); display:flex; flex-direction:column; gap:24px; padding:26px 0; }\nbody:has(#modules) .heading { margin:0; }\nbody:has(#modules) #active-section,body:has(#modules) #planned-section { display:flex; flex-direction:column; margin:0; }\nbody:has(#modules) #active-section { flex:1; min-height:240px; }\nbody:has(#modules) #planned-section { flex:1.7; min-height:340px; }\nbody:has(#modules) .module-grid { flex:1; grid-template-columns:repeat(4,minmax(0,1fr)); gap:18px; }\nbody:has(#modules) .module-card { padding:24px; border-radius:14px; min-height:210px; }\nbody:has(#modules) .module-top { flex-direction:column; align-items:flex-start; gap:16px; }\nbody:has(#modules) .module-link { cursor:pointer; transition:border-color .15s,box-shadow .15s; }\nbody:has(#modules) .module-link:hover { border-color:#d2a72d; box-shadow:0 8px 24px #2534440c; }\nbody:has(#modules) .module-link:focus-visible { outline:3px solid var(--focus); outline-offset:3px; }\nbody:has(#modules) .module-locked { background:#f9fafb; color:#697583; }\nbody:has(#modules) .module-description { margin:14px 0 22px; font-size:13px; line-height:1.7; color:#687482; }\nbody:has(#modules) .card-footer { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-top:auto; font-size:12px; color:#6d571a; }\nbody:has(#modules) .card-arrow { font-size:24px; line-height:1; }\nbody:has(#modules) .module-locked .card-footer { color:#87919b; }\nbody:has(#modules) .planned-grid { flex:1; grid-template-columns:repeat(3,minmax(0,1fr)); grid-auto-rows:minmax(145px,1fr); gap:18px; border:0; overflow:visible; }\nbody:has(#modules) .planned-item:nth-child(n) { flex-direction:column; align-items:flex-start; justify-content:space-between; gap:24px; min-height:145px; padding:24px; border:1px solid var(--line); border-radius:14px; background:white; color:#475666; font-size:16px; font-weight:650; }\nbody:has(#modules) .planned-item::after { content:'개발 예정'; padding:5px 10px; border-radius:6px; background:#f0f3f6; color:#788492; font-size:11px; font-weight:500; }\nbody:has(#login-form) { background:#f3f5f7; }\nbody:has(#login-form) > .sidebar,body:has(#login-form) .header { display:none; }\nbody:has(#login-form) .workspace { margin:0; padding:24px; }\nbody:has(#login-form) #main { max-width:none; margin:0; padding:0; }\n.login-shell { width:100%; min-height:calc(100svh - 48px); display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); align-items:center; overflow:hidden; border:1px solid #e1e7ef; border-radius:24px; background:white; box-shadow:0 16px 50px #23304108; }\n.login-intro { align-self:stretch; display:flex; flex-direction:column; justify-content:space-between; gap:48px; padding:clamp(32px,5vw,88px); background:#fff5ce; }\n.login-intro .brand { padding:0; font-size:21px; }\n.login-eyebrow { color:#8a6b22; font-size:12px; font-weight:700; letter-spacing:2px; }\n.login-intro h2 { font-size:clamp(36px,3.4vw,64px); line-height:1.3; letter-spacing:-2px; }\n.login-summary { margin-top:26px; color:#756a4b; font-size:15px; line-height:1.9; }\n.login-caption { margin:0; color:#92815a; font-size:12px; }\nbody:has(#login-form) .account-login { width:min(440px,100%); margin:0 auto; padding:48px 32px; border:0; border-radius:0; }\nbody:has(#login-form) .account-login h1 { font-size:30px; margin-bottom:28px; }\nbody:has(#login-form) .account-login label { margin:20px 0; font-size:14px; }\nbody:has(#login-form) .account-login input { height:50px; border-radius:9px; }\nbody:has(#login-form) .account-primary { height:50px; border-radius:9px; font-weight:700; }\nbody:has(#login-form) .account-text { margin-top:12px; min-height:40px; }\n@media(max-width:1250px) {\n body:has(#modules) .module-grid,body:has(#modules) .planned-grid { grid-template-columns:repeat(2,minmax(0,1fr)); }\n body:has(#modules) #active-section,body:has(#modules) #planned-section { flex:none; min-height:0; }\n}\n@media(max-width:760px) {\n body:has(#modules) .workspace { padding-inline:16px; }\n body:has(#modules) #main { min-height:0; }\n body:has(#modules) .module-grid,body:has(#modules) .planned-grid { grid-template-columns:1fr; gap:12px; }\n body:has(#login-form) .workspace { padding:12px; }\n .login-shell { min-height:calc(100svh - 24px); grid-template-columns:1fr; border-radius:18px; }\n .login-intro { padding:28px; gap:24px; }\n .login-intro h2 { font-size:32px; letter-spacing:-1px; }\n .login-summary { margin:16px 0 0; font-size:13px; }\n .login-caption { display:none; }\n body:has(#login-form) .account-login { padding:30px 28px; }\n}\n@media(prefers-reduced-motion:reduce) { body:has(#modules) .module-link { transition:none; } }\n"

SIDEBAR_JS = "// HUB sidebar toggle v1\nfunction initializeSidebarToggle() {\n  if (document.querySelector('#login-form')) return;\n  const sidebar = document.querySelector('.sidebar');\n  const header = document.querySelector('.header');\n  if (!sidebar || !header || document.querySelector('#sidebar-toggle')) return;\n  const preference = 'scm-hub-sidebar-hidden';\n  sidebar.id ||= 'hub-sidebar';\n  const group = document.createElement('div');\n  group.className = 'header-navigation';\n  const button = document.createElement('button');\n  button.id = 'sidebar-toggle';\n  button.className = 'sidebar-toggle';\n  button.type = 'button';\n  button.textContent = '☰';\n  button.setAttribute('aria-controls', sidebar.id);\n  const breadcrumb = header.querySelector('.breadcrumb');\n  header.prepend(group);\n  group.append(button);\n  if (breadcrumb) group.append(breadcrumb);\n  function apply(hidden) {\n    sidebar.hidden = hidden;\n    document.body.classList.toggle('sidebar-hidden', hidden);\n    button.setAttribute('aria-expanded', String(!hidden));\n    const label = hidden ? '사이드 메뉴 펼치기' : '사이드 메뉴 숨기기';\n    button.setAttribute('aria-label', label);\n    button.title = label;\n  }\n  let initial = false;\n  try { initial = localStorage.getItem(preference) === '1'; } catch {}\n  apply(initial);\n  button.addEventListener('click', () => {\n    const hidden = !sidebar.hidden;\n    apply(hidden);\n    try { localStorage.setItem(preference, hidden ? '1' : '0'); } catch {}\n  });\n  window.addEventListener('storage', event => {\n    if (event.key === preference || event.key === null) apply(event.newValue === '1');\n  });\n}\ninitializeSidebarToggle();\n"
SIDEBAR_CSS = '/* HUB sidebar toggle v1 */\n.header-navigation { display:flex; align-items:center; gap:14px; min-width:0; }\n.sidebar-toggle { display:inline-flex; align-items:center; justify-content:center; flex:0 0 36px; width:36px; height:36px; padding:0; border:1px solid #d7e0eb; border-radius:8px; background:#fff; color:#53636f; font:inherit; font-size:20px; cursor:pointer; }\n.sidebar-toggle:hover { background:#fff8df; border-color:#e4ce8a; }\n.sidebar-toggle:focus-visible { outline:2px solid var(--focus); outline-offset:3px; }\nbody.sidebar-hidden .workspace { margin-left:0; }\n@media(max-width:760px) { .header-navigation { gap:10px; } .sidebar-toggle { width:40px; height:40px; flex-basis:40px; } }\n'

LAUNCHER_INDEX = '<!doctype html>\n<html lang="ko">\n<head>\n  <meta charset="utf-8">\n  <meta name="viewport" content="width=device-width,initial-scale=1">\n  <title>SCM WORK</title>\n  <link rel="stylesheet" href="/style.css">\n  <link rel="stylesheet" href="/account.css">\n  <script type="module" src="/app.mjs"></script>\n</head>\n<body class="hub-launcher">\n  <a class="skip" href="#main">본문 바로가기</a>\n  <div class="workspace">\n    <header class="header"><a class="brand" href="/" aria-label="SCM WORK 홈"><span class="brand-mark" aria-hidden="true"></span><span>SCM WORK</span></a><div id="account"></div></header>\n    <main id="main" aria-label="업무 바로가기">\n      <p id="permission-notice" hidden>업무 권한 부여를 기다리고 있습니다.</p>\n      <div id="modules" class="module-grid"></div>\n    </main>\n  </div>\n</body>\n</html>\n'
LAUNCHER_RENDER = "function render() {\n  const grid = document.querySelector('#modules');\n  grid.replaceChildren();\n  for (const module of modules) {\n    const accessible = !!module.url && !!account && allowed(account, module.id);\n    const card = accessible ? systemLink(module, 'module-card module-link', '') : element('article', module.url ? 'module-card module-locked' : 'module-card module-planned');\n    card.replaceChildren();\n    card.dataset.module = module.id;\n    if (!accessible) card.setAttribute('aria-disabled', 'true');\n    const top = element('div', 'module-top');\n    const mark = element('span', 'module-icon');\n    if (iconPaths[module.id]) mark.append(icon(module.id));\n    else { mark.textContent = module.icon; mark.setAttribute('aria-hidden', 'true'); }\n    top.append(mark, element('h3', '', module.name));\n    const footer = element('div', 'card-footer');\n    footer.append(element('span', '', !module.url ? '개발 예정' : accessible ? '바로가기' : '권한 없음'));\n    if (accessible) { const arrow = element('span', 'card-arrow', '↗'); arrow.setAttribute('aria-hidden', 'true'); footer.append(arrow); }\n    card.append(top, element('p', 'module-description', module.description), footer);\n    grid.append(card);\n  }\n}\nrender();\n"
LAUNCHER_CSS = '/* HUB centered launcher v1 */\nbody.hub-launcher:has(#modules) .workspace { margin-left:0; padding:0 28px; }\nbody.hub-launcher:has(#modules) .header { height:68px; max-width:1440px; margin:0 auto; border-bottom:0; }\nbody.hub-launcher:has(#modules) .brand { font-size:18px; padding:0; }\nbody.hub-launcher:has(#modules) #main { width:100%; max-width:1080px; min-height:calc(100svh - 68px); margin:0 auto; padding:28px 0; display:flex; flex-direction:column; justify-content:center; gap:20px; }\nbody.hub-launcher:has(#modules) .module-grid { flex:none; grid-template-columns:repeat(3,minmax(0,1fr)); grid-auto-rows:minmax(158px,auto); gap:16px; }\nbody.hub-launcher:has(#modules) .module-card:last-child:nth-child(3n+1) { grid-column:2; }\nbody.hub-launcher:has(#modules) .module-card { min-height:158px; padding:20px; border-radius:14px; }\nbody.hub-launcher:has(#modules) .module-top { flex-direction:row; align-items:center; gap:12px; }\nbody.hub-launcher:has(#modules) .module-icon { width:36px; height:36px; flex-basis:36px; font-size:20px; }\nbody.hub-launcher:has(#modules) .module-card h3 { font-size:16px; }\nbody.hub-launcher:has(#modules) .module-description { margin:12px 0 18px; font-size:12px; }\nbody.hub-launcher:has(#modules) .card-footer { font-size:11px; }\nbody.hub-launcher:has(#modules) .module-planned { background:#edf0f3; border:1px dashed #d4dbe3; color:#85909d; cursor:not-allowed; box-shadow:none; }\nbody.hub-launcher:has(#modules) .module-planned .module-icon { background:#e5e9ee; border-color:#d9dfe7; color:#929ba6; }\nbody.hub-launcher:has(#modules) .module-planned .module-description,body.hub-launcher:has(#modules) .module-planned .card-footer { color:#8994a1; }\nbody.hub-launcher:has(#modules) .module-planned:hover { border-color:#d4dbe3; box-shadow:none; }\nbody.hub-launcher:has(#modules) #permission-notice { margin:0; }\n@media(max-width:760px) {\n body.hub-launcher:has(#modules) .workspace { padding-inline:14px; }\n body.hub-launcher:has(#modules) .header { height:auto; min-height:64px; gap:12px; padding-block:12px; }\n body.hub-launcher:has(#modules) #main { min-height:calc(100svh - 64px); padding:18px 0; }\n body.hub-launcher:has(#modules) .module-grid { gap:10px; }\n body.hub-launcher:has(#modules) .module-card { padding:12px; }\n body.hub-launcher:has(#modules) .module-top { flex-direction:column; align-items:flex-start; gap:10px; }\n body.hub-launcher:has(#modules) .module-card h3 { font-size:13px; overflow-wrap:anywhere; }\n body.hub-launcher:has(#modules) .module-description { font-size:11px; }\n}\n'

PLANNED_FOOTER = '    <footer class="launcher-planned" aria-label="개발 예정 업무"><span>개발 예정</span><p id="planned-text"></p></footer>'
PLANNED_FOOTER_CSS = '/* HUB planned items footer v1 */\nbody.hub-launcher:has(#modules) .workspace { min-height:100svh; display:flex; flex-direction:column; }\nbody.hub-launcher:has(#modules) .header { width:100%; flex-shrink:0; }\nbody.hub-launcher:has(#modules) #main { flex:1; min-height:0; }\nbody.hub-launcher:has(#modules) .launcher-planned { flex-shrink:0; display:flex; align-items:baseline; gap:12px; padding:20px 0; color:#8994a1; font-size:12px; line-height:1.8; }\nbody.hub-launcher:has(#modules) .launcher-planned > span { flex-shrink:0; color:#778493; font-weight:600; }\nbody.hub-launcher:has(#modules) #planned-text { margin:0; overflow-wrap:anywhere; }\n@media(max-width:760px) { body.hub-launcher:has(#modules) .launcher-planned { gap:8px; font-size:11px; padding:16px 0; } }\n'

TOP_CARDS_CSS = '/* HUB top-aligned cards v1 */\nbody.hub-launcher:has(#modules) #main { justify-content:flex-start; padding-top:32px; padding-bottom:40px; }\n@media(max-width:760px) { body.hub-launcher:has(#modules) #main { padding-top:24px; padding-bottom:32px; } }\n'


def render_updates(public):
    originals = {name: (public/name).read_bytes() for name in ('app.mjs','login.html','style.css')}
    expected = {'app.mjs':'eb545ff7e7f06ff7978a0681547c5712f7c6c3b90d359f364d2df4fc58e1d17f',
                'login.html':'3137e26c3a8ca20cde8377a22223a9ee29813a1667e70746a01c05e4ffb34106'}
    for name, digest in expected.items():
        if hashlib.sha256(originals[name]).hexdigest() != digest:
            raise RuntimeError('Unexpected UI version: '+name+'; no files were changed')
    app = originals['app.mjs'].decode()
    start = app.index('  for (const module of active) {')
    end = app.index('  for (const module of planned)', start)
    app = app[:start] + CARDS + app[end:]
    login = originals['login.html'].decode()
    if login.count('<section class="account-login">') != 1 or login.count('</section></main>') != 1:
        raise RuntimeError('Unexpected login structure')
    login = login.replace('<section class="account-login">',INTRO+'<section class="account-login">').replace('</section></main>','</section></div></main>')
    style = originals['style.css'].decode()
    if '/* HUB card login and whole-card navigation v1 */' in style:
        raise RuntimeError('UI theme already exists')
    return originals, {'style.css': (style+'\n'+CSS).encode(), 'login.html':login.encode(), 'app.mjs':app.encode()}



def render_sidebar_updates(public):
    originals = {name:(public/name).read_bytes() for name in ('account-ui.mjs','style.css')}
    if b'// HUB sidebar toggle v1' in originals['account-ui.mjs'] or b'/* HUB sidebar toggle v1 */' in originals['style.css']:
        raise RuntimeError('Sidebar toggle already exists; no files were changed')
    if b'export function renderAccount' not in originals['account-ui.mjs']:
        raise RuntimeError('Unexpected common account UI module')
    updated = {'account-ui.mjs':originals['account-ui.mjs']+b'\n'+SIDEBAR_JS.encode(),
               'style.css':originals['style.css']+b'\n'+SIDEBAR_CSS.encode()}
    return originals,updated



def render_launcher_updates(public):
    originals={name:(public/name).read_bytes() for name in ('app.mjs','index.html','style.css')}
    expected={'app.mjs':'c85a8580bd4713267448258e09003042e8ce3bc87d4ab27b234c17e1365e4f2b',
              'index.html':'2e0aa023dccd283b5609e3abd783b693cb0a6ebdc8269f1bcf382293c09828b9'}
    for name,digest in expected.items():
        if hashlib.sha256(originals[name]).hexdigest()!=digest:
            raise RuntimeError('Unexpected home UI version: '+name+'; no files were changed')
    app=originals['app.mjs'].decode()
    start=app.index('for (const module of modules.filter')
    end=app.index('\nasync function refreshAccount',start)
    app=app[:start]+LAUNCHER_RENDER+app[end:]
    app=app.replace("render(document.querySelector('#search').value)",'render()')
    style=originals['style.css'].decode()
    if '/* HUB centered launcher v1 */' in style:raise RuntimeError('Centered launcher already exists')
    return originals,{'style.css':(style+'\n'+LAUNCHER_CSS).encode(),
                      'index.html':LAUNCHER_INDEX.encode(),'app.mjs':app.encode()}



def render_planned_footer_updates(public):
    originals={name:(public/name).read_bytes() for name in ('app.mjs','index.html','style.css')}
    expected={'app.mjs':'f8d5ea17927618e1b91d578a5c35b7f512898badee63855243872c9afef2141b',
              'index.html':'a5c2a718e933da492238148546ac4620c19175acdb758385107fc1520831e486'}
    for name,digest in expected.items():
        if hashlib.sha256(originals[name]).hexdigest()!=digest:
            raise RuntimeError('Unexpected launcher UI version: '+name+'; no files were changed')
    app=originals['app.mjs'].decode()
    old='  for (const module of modules) {'
    new="  const planned = document.querySelector('#planned-text');\n  planned.textContent = modules.filter(module => !module.url).map(module => module.name).join(' · ');\n  for (const module of modules.filter(module => module.url)) {"
    if app.count(old)!=1:raise RuntimeError('Unexpected module renderer')
    app=app.replace(old,new)
    index=originals['index.html'].decode()
    if index.count('    </main>')!=1:raise RuntimeError('Unexpected launcher structure')
    index=index.replace('    </main>','    </main>\n'+PLANNED_FOOTER)
    style=originals['style.css'].decode()
    if '/* HUB planned items footer v1 */' in style:raise RuntimeError('Planned footer already exists')
    return originals,{'style.css':(style+'\n'+PLANNED_FOOTER_CSS).encode(),
                      'index.html':index.encode(),'app.mjs':app.encode()}



def render_top_cards_updates(public):
    app=(public/'app.mjs').read_bytes()
    if hashlib.sha256(app).hexdigest()=='f8d5ea17927618e1b91d578a5c35b7f512898badee63855243872c9afef2141b':
        originals,updated=render_planned_footer_updates(public)
    else:
        originals={name:(public/name).read_bytes() for name in ('app.mjs','index.html','style.css')}
        expected={'app.mjs':'c7ffcbb177049a18ffbac6994503a074a048ff21c6d0f969cef936634d29fae1',
                  'index.html':'d4730c6f479ae73dc9397db705acc1f7708f89e99f66bb5667de4169c9a9d0d3'}
        for name,digest in expected.items():
            if hashlib.sha256(originals[name]).hexdigest()!=digest:
                raise RuntimeError('Unexpected launcher UI version: '+name+'; no files were changed')
        updated=dict(originals)
    if b'/* HUB top-aligned cards v1 */' in updated['style.css']:
        raise RuntimeError('Top-aligned cards already applied')
    updated['style.css']+=b'\n'+TOP_CARDS_CSS.encode()
    return originals,updated


def install(public, contents, metadata):
    for name, data in contents.items():
        target = public/name
        temporary = target.with_name(target.name+'.ui-new')
        temporary.write_bytes(data)
        st = metadata[name]
        os.chmod(temporary, st.st_mode & 0o777)
        os.chown(temporary, st.st_uid, st.st_gid)
        os.replace(temporary,target)


def run(command):
    result = subprocess.run(command,capture_output=True,text=True)
    if result.returncode:
        raise RuntimeError('Command failed: '+' '.join(command[:2]))
    return result.stdout


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--expected-host',required=True)
    parser.add_argument('--backup-root',type=Path,required=True)
    parser.add_argument('--origin',required=True)
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--sidebar-toggle',action='store_true')
    mode.add_argument('--launcher-home',action='store_true')
    mode.add_argument('--planned-footer',action='store_true')
    mode.add_argument('--top-cards',action='store_true')
    args=parser.parse_args()
    if os.geteuid()!=0 or socket.gethostname()!=args.expected_host:
        raise SystemExit('STOP: Run as root on the expected HUB host.')
    ids=run(['docker','ps','-q','--filter','label=com.scm.work-hub=app']).split()
    if len(ids)!=1:raise RuntimeError('Expected one HUB container')
    info=json.loads(run(['docker','inspect',ids[0]]))[0]
    mounts=[m for m in info['Mounts'] if m['Destination']=='/hub-sso']
    if len(mounts)!=1:raise RuntimeError('Unexpected HUB source mount')
    public=Path(mounts[0]['Source'])/'public'
    render=render_top_cards_updates if args.top_cards else render_planned_footer_updates if args.planned_footer else render_launcher_updates if args.launcher_home else render_sidebar_updates if args.sidebar_toggle else render_updates
    originals,updated=render(public)
    metadata={name:(public/name).stat() for name in originals}
    recovery=Path(tempfile.mkdtemp(prefix='hub-ui-cards-',dir=args.backup_root))
    os.chmod(recovery,0o700)
    for name in originals:shutil.copy2(public/name,recovery/name)
    check=public/'.ui-check.mjs'
    if check.exists():raise RuntimeError('UI syntax-check file already exists')
    try:
        check.write_bytes(updated['account-ui.mjs' if args.sidebar_toggle else 'app.mjs']);check.chmod(0o644)
        run(['docker','exec',ids[0],'node','--check','/hub-sso/public/.ui-check.mjs'])
    finally:check.unlink(missing_ok=True)
    try:
        install(public,updated,metadata)
        if args.top_cards:
            probes=(('/app.mjs',b'planned.textContent'),('/style.css',b'HUB top-aligned cards v1'))
        elif args.planned_footer:
            probes=(('/app.mjs',b'planned.textContent'),('/style.css',b'HUB planned items footer v1'))
        elif args.launcher_home:
            probes=(('/app.mjs',b'card.dataset.module'),('/style.css',b'HUB centered launcher v1'))
        elif args.sidebar_toggle:
            probes=(('/account-ui.mjs',b'initializeSidebarToggle'),('/style.css',b'HUB sidebar toggle v1'))
        else:
            probes=(('/login',b'login-shell'),('/app.mjs',b'module-link'),('/style.css',b'whole-card navigation v1'))
        for route,marker in probes:
            with urlopen(args.origin+route,timeout=15) as response:
                if response.status!=200 or marker not in response.read():
                    raise RuntimeError('Public UI verification failed: '+route)
    except BaseException:
        install(public,originals,metadata)
        print('ROLLBACK COMPLETE: previous UI restored.')
        raise
    if args.top_cards: print('PASS: top-aligned cards with spacing and planned-text footer deployed.')
    elif args.planned_footer: print('PASS: planned modules moved to bottom-left text; active cards preserved.')
    elif args.launcher_home: print('PASS: centered three-column HUB home deployed; all module entries preserved.')
    elif args.sidebar_toggle: print('PASS: sidebar hide/show control deployed.')
    else: print('PASS: full-screen card login and whole-card navigation deployed.')
    print('BACKUP:',recovery)
    print('No container restart or account/SSO configuration change was required.')


if __name__=='__main__':main()
