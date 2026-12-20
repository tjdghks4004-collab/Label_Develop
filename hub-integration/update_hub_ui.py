"""Apply the card login and native whole-card navigation to a staged HUB UI.

Only public UI assets are changed. No account, client key, or DB is read.
"""
import argparse
import hashlib
import json
import os
import re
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

ADMIN_AUDIT_UI = "const accountRoleNames = {member:'일반',master:'마스터'};\nconst logisticsRoleNames = {viewer:'조회 전용',editor:'입력 담당',admin:'관리자'};\nconst permissionNames = {label:'라벨 관리',packing:'패킹리스트',logistics:'물류비 관리',checklist:'체크리스트'};\nfunction auditChanges(record) {\n  const before = record.before || {};\n  const after = record.after || {};\n  const changes = [];\n  const value = (item, names) => item == null ? '기록 없음' : names[item] || String(item);\n  const enabled = item => item == null ? '기록 없음' : item === true || item === 1 ? '사용 중' : '사용 중지';\n  const permissions = items => Array.isArray(items) ? [...new Set(items)].sort().map(item => permissionNames[item] || item).join(', ') || '없음' : '기록 없음';\n  function compare(label, oldValue, newValue) { if (oldValue !== newValue) changes.push([label,oldValue,newValue]); }\n  if (!record.before) changes.push(['계정 등록','없음',after.username || '새 계정']);\n  compare('계정 권한',value(before.role,accountRoleNames),value(after.role,accountRoleNames));\n  compare('사용 상태',enabled(before.active),enabled(after.active));\n  compare('업무 접근',permissions(before.permissions),permissions(after.permissions));\n  compare('물류비 권한',value(before.logisticsRole,logisticsRoleNames),value(after.logisticsRole,logisticsRoleNames));\n  if (after.event === 'host-password-reset') {\n    changes.push(['비밀번호','기존 비밀번호','재설정 완료']);\n    if (after.sessionsRevoked) changes.push(['로그인 상태','기존 로그인','전체 로그인 해제']);\n  }\n  return changes;\n}\nasync function loadAudit() {\n  const data = await request('audit');\n  const names = new Map(userNames);\n  for (const record of data.records) for (const account of [record.before,record.after]) {\n    if (account?.id && account.username && !names.has(account.id)) names.set(account.id,account.username);\n  }\n  $('#audit-panel').hidden = false;\n  const root = $('#audit-rows');\n  root.replaceChildren();\n  if (!data.records.length) {\n    const row = el('tr'), cell = el('td','권한 변경 이력이 없습니다.');\n    cell.colSpan = 4; cell.className = 'audit-empty'; row.append(cell); root.append(row); return;\n  }\n  for (const record of data.records) {\n    const row = el('tr');\n    const dateCell = el('td');\n    const date = new Date(record.at);\n    if (Number.isFinite(date.getTime())) {\n      const time = el('time'); time.dateTime = date.toISOString();\n      const day = el('span',date.toLocaleDateString('ko-KR',{timeZone:'Asia/Seoul',year:'numeric',month:'2-digit',day:'2-digit'}));\n      const clock = el('span',date.toLocaleTimeString('ko-KR',{timeZone:'Asia/Seoul',hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'}));\n      clock.className = 'audit-clock'; time.append(day,clock); dateCell.append(time);\n    } else dateCell.textContent = '일시 확인 불가';\n    const actor = record.actorId === 'host-admin' || record.after?.event === 'host-password-reset' ? '서버 관리자' : names.get(record.actorId) || '확인 불가';\n    const target = record.after?.username || record.before?.username || names.get(record.targetId) || '확인 불가';\n    const details = el('td');\n    const changes = auditChanges(record);\n    if (!changes.length) details.append(el('span','계정 설정 저장 (변경 없음)'));\n    else {\n      const list = el('ul'); list.className = 'audit-changes';\n      for (const [field,before,after] of changes) {\n        const item = el('li'), label = el('span',field), oldValue = el('span',before), arrow = el('span','→'), newValue = el('strong',after);\n        label.className = 'audit-field'; oldValue.className = 'audit-before'; arrow.className = 'audit-arrow'; arrow.setAttribute('aria-hidden','true');\n        item.append(label,oldValue,arrow,newValue); list.append(item);\n      }\n      details.append(list);\n    }\n    row.append(dateCell,el('td',actor),el('td',target),details); root.append(row);\n  }\n}\n"
ADMIN_CSS = '/* HUB clean admin and readable audit v1 */\nbody.hub-admin .workspace { margin-left:0; padding-inline:28px; }\nbody.hub-admin .header { max-width:1440px; height:68px; margin:0 auto; }\nbody.hub-admin #main { max-width:1440px; padding-top:32px; }\nbody.hub-admin .breadcrumb a { color:#596a7b; }\nbody.hub-admin .breadcrumb a:hover { color:#9b751f; text-decoration:underline; }\nbody.hub-admin #audit-panel { margin-top:32px; }\n.audit-toolbar { display:flex; align-items:center; justify-content:space-between; gap:16px; margin-bottom:14px; }\n.audit-toolbar h2 { margin:0; font-size:17px; }\n.audit-toolbar p { margin:5px 0 0; color:#81909f; font-size:12px; }\n.audit-toolbar button { min-height:36px; padding:7px 13px; border:1px solid #d7e0eb; border-radius:7px; background:white; color:#526273; font:inherit; font-size:12px; cursor:pointer; }\n.admin-table.audit-table { width:100%; min-width:680px; table-layout:fixed; }\n.audit-table th:nth-child(1) { width:135px; }\n.audit-table th:nth-child(2),.audit-table th:nth-child(3) { width:115px; }\n.audit-table td { vertical-align:top; line-height:1.7; overflow-wrap:anywhere; }\n.audit-table time { display:flex; flex-direction:column; font-size:12px; }\n.audit-clock { color:#81909f; }\n.audit-changes { list-style:none; margin:0; padding:0; display:flex; flex-direction:column; gap:9px; }\n.audit-changes li { display:flex; align-items:baseline; flex-wrap:wrap; gap:6px 10px; }\n.audit-field { display:inline-block; min-width:82px; color:#596c7f; font-size:12px; font-weight:600; }\n.audit-before { color:#86929e; }\n.audit-arrow { color:#a4adb6; }\n.audit-changes strong { color:#304c42; font-weight:600; }\n.audit-table .audit-empty { padding:30px; text-align:center; color:#81909f; }\n@media(max-width:760px) {\n body.hub-admin .workspace { padding-inline:16px; }\n body.hub-admin .header { height:auto; min-height:64px; }\n body.hub-admin #main { padding-top:24px; }\n}\n'

LOGOUT_TAIL = "let loggingOut = false;\nlet redirecting = false;\nfunction showLogin() {\n  if (redirecting) return;\n  redirecting = true;\n  account = null;\n  document.querySelector('#modules').replaceChildren();\n  location.replace('/login');\n}\nasync function refreshAccount() {\n  if (loggingOut || redirecting) return;\n  try {\n    const fresh = await currentSession();\n    if (loggingOut || redirecting) return;\n    account = fresh;\n    if (!account) { showLogin(); return; }\n    renderAccount(account);\n    const button = document.querySelector('#logout');\n    if (button) button.onclick = async () => {\n      if (loggingOut) return;\n      loggingOut = true;\n      button.disabled = true;\n      try { await logout(account); showLogin(); }\n      catch (error) { loggingOut = false; button.disabled = false; alert(error.message); }\n    };\n    document.querySelector('#permission-notice').hidden = account.user.role === 'master' || account.user.permissions.length > 0;\n    render();\n  } catch { renderAccount(null); }\n}\nlistenLogout(showLogin);\nwindow.addEventListener('focus', refreshAccount);\nwindow.addEventListener('pageshow', event => { if (event.persisted) refreshAccount(); });\nawait refreshAccount();\n"

SIGNUP_LOGIN_JS = "import {currentSession,renderAccount} from './account-ui.mjs';\nconst $=selector=>document.querySelector(selector);\nlet register=false,submitting=false;\nconst usernameKey='scm-hub-remembered-username';\nconst usernameInput=$('#login-username');\nconst rememberUsername=$('#remember-username');\nconst rememberLogin=$('#remember-login');\nfunction storageUnavailable(){if(rememberUsername){rememberUsername.checked=false;rememberUsername.disabled=true;}if($('#remember-notice'))$('#remember-notice').hidden=false;}\nif(rememberUsername){\n  try{const saved=localStorage.getItem(usernameKey);if(saved&&saved.length>=3&&saved.length<=100){usernameInput.value=saved;rememberUsername.checked=true;}}catch{storageUnavailable();}\n  rememberUsername.addEventListener('change',()=>{if(!rememberUsername.checked)try{localStorage.removeItem(usernameKey);}catch{storageUnavailable();}});\n}\nconst target=new URLSearchParams(location.search).get('returnTo')||'/';\nconst returnTo=['/','/checklist','/admin','/launch/label','/launch/packing','/launch/logistics','/launch/checklist'].includes(target)||/^\\/sso\\/authorize\\?module=(label|packing|logistics)&state=[a-f0-9]{64}$/.test(target)?target:'/';\ntry{const session=await currentSession();renderAccount(session);if(session)location.replace(returnTo);}catch(error){$('#login-error').textContent=error.message;}\nfunction setBusy(busy){submitting=busy;for(const id of ['login-submit','signup-submit','login-switch'])$('#'+id).disabled=busy;}\n$('#login-switch').onclick=()=>{\n  if(submitting)return;\n  register=!register;\n  $('#signup-form').reset();\n  $('#login-password').value='';\n  $('#signup-username').value='';\n  $('#signup-password').value='';\n  $('#signup-password-confirm').value='';\n  $('#login-form').hidden=register;\n  $('#signup-form').hidden=!register;\n  $('#login-title').textContent=register?'계정 만들기':'로그인';\n  document.title=register?'계정 만들기 · SCM WORK':'로그인 · SCM WORK';\n  $('#login-description').textContent=register?'새 아이디와 비밀번호를 입력하세요. 업무 사용에는 관리자의 권한 부여가 필요합니다.':'SCM WORK 계정으로 로그인하세요.';\n  $('#login-switch').textContent=register?'로그인으로 돌아가기':'계정 만들기';\n  $('#login-error').textContent='';\n  (register?$('#signup-username'):usernameInput).focus();\n};\nasync function send(path,payload){const response=await fetch('/api/'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});const data=await response.json();if(!response.ok)throw Error(data.error);return data;}\n$('#login-form').onsubmit=async event=>{\n  event.preventDefault();if(submitting)return;setBusy(true);$('#login-error').textContent='';\n  try{\n    const payload={username:usernameInput.value,password:$('#login-password').value};\n    if(rememberLogin)payload.remember=rememberLogin.checked;\n    const data=await send('login',payload);\n    if(rememberUsername&&!rememberUsername.disabled)try{if(rememberUsername.checked)localStorage.setItem(usernameKey,data.user.username);else localStorage.removeItem(usernameKey);}catch{storageUnavailable();}\n    $('#login-password').value='';location.replace(returnTo);\n  }catch(error){$('#login-error').textContent=error.message;}finally{setBusy(false);}\n};\n$('#signup-form').onsubmit=async event=>{\n  event.preventDefault();if(submitting)return;$('#login-error').textContent='';\n  if($('#signup-password').value!==$('#signup-password-confirm').value){$('#login-error').textContent='새 비밀번호와 비밀번호 확인이 일치하지 않습니다.';$('#signup-password-confirm').focus();return;}\n  setBusy(true);\n  try{\n    const payload={username:$('#signup-username').value,password:$('#signup-password').value};\n    if(rememberLogin)payload.remember=false;\n    const data=await send('register',payload);\n    $('#signup-form').reset();$('#signup-form').hidden=true;$('#login-form').hidden=true;\n    $('#login-title').textContent='계정 생성 완료';document.title='계정 생성 완료 · SCM WORK';\n    $('#login-description').hidden=true;$('#created-username').textContent=data.user.username;\n    $('#signup-complete').hidden=false;$('#login-switch').hidden=true;\n  }catch(error){$('#login-error').textContent=error.message;}finally{setBusy(false);}\n};\n"
SIGNUP_HTML = '<form id="signup-form" name="create-account" aria-labelledby="login-title" hidden>\n<label>새 아이디<input id="signup-username" name="new-username" autocomplete="off" placeholder="새 아이디 입력" minlength="3" maxlength="100" required></label>\n<label>새 비밀번호<input id="signup-password" name="new-password" type="password" autocomplete="new-password" placeholder="8자 이상 입력" minlength="8" maxlength="256" required></label>\n<label>비밀번호 확인<input id="signup-password-confirm" name="new-password-confirm" type="password" autocomplete="new-password" placeholder="새 비밀번호 다시 입력" minlength="8" maxlength="256" required></label>\n<button id="signup-submit" class="account-primary" type="submit">새 계정 만들기</button>\n</form>\n<section id="signup-complete" class="signup-complete" role="status" hidden><h2>계정이 만들어졌습니다.</h2><p><strong id="created-username"></strong> 계정으로 등록되었습니다.</p><p>업무 접근 권한은 관리자에게 요청해주세요.</p><a class="account-primary" href="/">업무 홈으로 이동</a></section>\n'
SIGNUP_CSS = '/* HUB separate registration form v1 */\nbody:has(#login-form) .account-description { margin:-12px 0 24px; color:#778595; font-size:13px; line-height:1.8; }\nbody:has(#login-form) .signup-complete h2 { margin:0 0 14px; font-size:20px; }\nbody:has(#login-form) .signup-complete p { margin:10px 0; color:#647485; font-size:13px; line-height:1.8; }\nbody:has(#login-form) .signup-complete .account-primary { display:flex; align-items:center; justify-content:center; margin-top:26px; }\n'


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



def render_clean_admin_updates(public):
    originals={name:(public/name).read_bytes() for name in ('admin-ui.mjs','admin.html','style.css')}
    expected={'admin-ui.mjs':'eedab231da7d5eedeb9c5a4e95d349bde8ebe70dddf0d07779e1cade1a1e5cd6',
              'admin.html':'26c93bcb416ea8bfe8d38cc4bdba137895c41af64d2864959d78a0ba9fe10e90'}
    for name,digest in expected.items():
        if hashlib.sha256(originals[name]).hexdigest()!=digest:
            raise RuntimeError('Unexpected admin UI version: '+name+'; no files were changed')
    app=originals['admin-ui.mjs'].decode()
    app=app.replace('let session;function header()','let session;let userNames=new Map();function header()')
    app=app.replace("async function load(){const data=await request('users');", "async function load(){const data=await request('users');userNames=new Map(data.users.map(user=>[user.id,user.username]));")
    start=app.index('async function loadAudit(){')
    end=app.index("if(session?.user.role==='master')",start)
    app=app[:start]+ADMIN_AUDIT_UI+app[end:]
    html=originals['admin.html'].decode().replace('<body>','<body class="hub-admin">')
    html,count=re.subn(r'<aside class="sidebar">.*?</aside>','',html)
    if count!=1:raise RuntimeError('Unexpected admin sidebar structure')
    html=html.replace('<div class="breadcrumb">워크스페이스 <span>/</span> 관리</div>','<div class="breadcrumb"><a href="/">업무 홈</a><span>/</span>관리</div>')
    html=html.replace('<h2>권한 변경 이력</h2><button id="audit-refresh" type="button">새로고침</button>','<div class="audit-toolbar"><div><h2>권한 변경 이력</h2><p>최근 200건 · 한국 시간</p></div><button id="audit-refresh" type="button">새로고침</button></div>')
    html=html.replace('<table class="admin-table"><thead><tr><th>일시</th><th>변경자 ID</th><th>대상 계정</th><th>변경 전</th><th>변경 후</th></tr>','<table class="admin-table audit-table"><thead><tr><th>일시</th><th>변경자</th><th>대상 계정</th><th>변경 내용</th></tr>')
    style=originals['style.css'].decode()
    if '/* HUB clean admin and readable audit v1 */' in style:raise RuntimeError('Clean admin theme already exists')
    return originals,{'style.css':(style+'\n'+ADMIN_CSS).encode(),
                      'admin.html':html.encode(),'admin-ui.mjs':app.encode()}



def render_logout_redirect_updates(public):
    original=(public/'app.mjs').read_bytes()
    if hashlib.sha256(original).hexdigest()!='c7ffcbb177049a18ffbac6994503a074a048ff21c6d0f969cef936634d29fae1':
        raise RuntimeError('Unexpected home UI version; no files were changed')
    app=original.decode()
    start=app.index('async function refreshAccount(){')
    return {'app.mjs':original},{'app.mjs':(app[:start]+LOGOUT_TAIL).encode()}



def render_separate_signup_updates(public):
    originals={name:(public/name).read_bytes() for name in ('login.mjs','login.html','style.css')}
    versions={('c154cc5fc38a76b28ebb7e47e9c692639cf40d7aac837d89d82382f853ef96fc','f1cb99b2441478dd082b0eb17ac4f7a6e8867641b096a6c173a93f73f0000a25'),
              ('0a574a78c58d14f018b4fe65007924d7b1ad15cf737682cce89b77ff7e9c3348','3523c2311a1e01707726d53e4bf108c68bf8c155154f0078e1c2826f305cd0fb')}
    pair=tuple(hashlib.sha256(originals[name]).hexdigest() for name in ('login.mjs','login.html'))
    if pair not in versions:raise RuntimeError('Unexpected login UI version; no files were changed')
    html=originals['login.html'].decode()
    html=html.replace('<h1 id="login-title">로그인</h1>','<h1 id="login-title" aria-live="polite">로그인</h1><p id="login-description" class="account-description">SCM WORK 계정으로 로그인하세요.</p>')
    html=html.replace('<form id="login-form">','<form id="login-form" name="hub-login" aria-labelledby="login-title">')
    anchor='</form><p id="login-error"'
    if html.count(anchor)!=1:raise RuntimeError('Unexpected login form structure')
    html=html.replace(anchor,'</form>'+SIGNUP_HTML+'<p id="login-error"')
    style=originals['style.css'].decode()
    if '/* HUB separate registration form v1 */' in style:raise RuntimeError('Separate signup already exists')
    return originals,{'style.css':(style+'\n'+SIGNUP_CSS).encode(),
                      'login.html':html.encode(),'login.mjs':SIGNUP_LOGIN_JS.encode()}



def render_admin_logout_updates(public):
    original=(public/'admin-ui.mjs').read_bytes()
    versions={'9a18004cb90592b84391a5f0b3e64c00bc31467ae045de61be41555cb908c3ab',
              'eedab231da7d5eedeb9c5a4e95d349bde8ebe70dddf0d07779e1cade1a1e5cd6'}
    if hashlib.sha256(original).hexdigest() not in versions:
        raise RuntimeError('Unexpected admin UI version; no files were changed')
    app=original.decode()
    old="await logout(session);location.replace('/');"
    listener="listenLogout(()=>location.replace('/login?returnTo=%2Fadmin'));"
    if app.count(old)!=2 or app.count(listener)!=1:raise RuntimeError('Unexpected admin logout handlers')
    redirect="let logoutRedirecting=false;function logoutToLogin(){if(logoutRedirecting)return;logoutRedirecting=true;location.replace('/login');}\n"
    app=app.replace('function header(){',redirect+'function header(){',1)
    app=app.replace(old,"await logout(session);logoutToLogin();")
    app=app.replace(listener,"listenLogout(logoutToLogin);")
    return {'admin-ui.mjs':original},{'admin-ui.mjs':app.encode()}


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
    mode.add_argument('--clean-admin',action='store_true')
    mode.add_argument('--logout-redirect',action='store_true')
    mode.add_argument('--separate-signup',action='store_true')
    mode.add_argument('--admin-logout-home',action='store_true')
    args=parser.parse_args()
    if os.geteuid()!=0 or socket.gethostname()!=args.expected_host:
        raise SystemExit('STOP: Run as root on the expected HUB host.')
    ids=run(['docker','ps','-q','--filter','label=com.scm.work-hub=app']).split()
    if len(ids)!=1:raise RuntimeError('Expected one HUB container')
    info=json.loads(run(['docker','inspect',ids[0]]))[0]
    mounts=[m for m in info['Mounts'] if m['Destination']=='/hub-sso']
    if len(mounts)!=1:raise RuntimeError('Unexpected HUB source mount')
    public=Path(mounts[0]['Source'])/'public'
    render=render_admin_logout_updates if args.admin_logout_home else render_separate_signup_updates if args.separate_signup else render_logout_redirect_updates if args.logout_redirect else render_clean_admin_updates if args.clean_admin else render_top_cards_updates if args.top_cards else render_planned_footer_updates if args.planned_footer else render_launcher_updates if args.launcher_home else render_sidebar_updates if args.sidebar_toggle else render_updates
    originals,updated=render(public)
    metadata={name:(public/name).stat() for name in originals}
    recovery=Path(tempfile.mkdtemp(prefix='hub-ui-cards-',dir=args.backup_root))
    os.chmod(recovery,0o700)
    for name in originals:shutil.copy2(public/name,recovery/name)
    check=public/'.ui-check.mjs'
    if check.exists():raise RuntimeError('UI syntax-check file already exists')
    try:
        script_name='login.mjs' if args.separate_signup else 'admin-ui.mjs' if args.clean_admin or args.admin_logout_home else 'account-ui.mjs' if args.sidebar_toggle else 'app.mjs'
        check.write_bytes(updated[script_name]);check.chmod(0o644)
        run(['docker','exec',ids[0],'node','--check','/hub-sso/public/.ui-check.mjs'])
    finally:check.unlink(missing_ok=True)
    try:
        install(public,updated,metadata)
        if args.admin_logout_home:
            probes=(('/admin-ui.mjs',b'listenLogout(logoutToLogin)'),)
        elif args.separate_signup:
            probes=(('/login',b'id="signup-form"'),('/login.mjs',b'signup-password-confirm'),('/style.css',b'HUB separate registration form v1'))
        elif args.logout_redirect:
            probes=(('/app.mjs',b'function showLogin()'),)
        elif args.clean_admin:
            probes=(('/admin',b'hub-admin'),('/admin-ui.mjs',b'function auditChanges'),('/style.css',b'HUB clean admin and readable audit v1'))
        elif args.top_cards:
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
    if args.admin_logout_home: print('PASS: admin logout opens a fresh login and subsequent sign-in starts at work home.')
    elif args.separate_signup: print('PASS: separate blank signup form, password confirmation, and account-created screen deployed.')
    elif args.logout_redirect: print('PASS: HUB logout now redirects directly to the login page.')
    elif args.clean_admin: print('PASS: admin sidebar removed and audit history formatted for reading.')
    elif args.top_cards: print('PASS: top-aligned cards with spacing and planned-text footer deployed.')
    elif args.planned_footer: print('PASS: planned modules moved to bottom-left text; active cards preserved.')
    elif args.launcher_home: print('PASS: centered three-column HUB home deployed; all module entries preserved.')
    elif args.sidebar_toggle: print('PASS: sidebar hide/show control deployed.')
    else: print('PASS: full-screen card login and whole-card navigation deployed.')
    print('BACKUP:',recovery)
    print('No container restart or account/SSO configuration change was required.')


if __name__=='__main__':main()
