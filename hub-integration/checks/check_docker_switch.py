import importlib.util,json,subprocess,tempfile,uuid
from pathlib import Path
from unittest.mock import patch

module=Path(__file__).resolve().parents[1]/'activate.py'
spec=importlib.util.spec_from_file_location('activate',module);a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
name='sso-switch-test-'+uuid.uuid4().hex[:10];network=name+'-net';volume=name+'-db';containers=set()
def run(args):return subprocess.check_output(['docker',*args],text=True).strip()
run(['network','create',network]);run(['volume','create',volume])
try:
 with tempfile.TemporaryDirectory(prefix='sso-switch-') as directory:
  root=Path(directory);recovery=root/'recovery';recovery.mkdir()
  (root/'server.mjs').write_text("import http from 'node:http';http.createServer((q,r)=>{r.setHeader('Content-Type','application/json');r.end(JSON.stringify({ok:true,marker:process.env.MARKER}))}).listen(3000,'0.0.0.0');")
  run(['run','--rm','--network','none','--mount','type=volume,src='+volume+',dst=/data','node:24-alpine','sh','-c','printf preserved-data > /data/sentinel'])
  old=run(['run','-d','--name',name,'--network',network,'--network-alias','hub','--read-only','--user','1000:1000','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','128m','--tmpfs','/tmp:rw,size=16m','--mount','type=volume,src='+volume+',dst=/data','--mount','type=bind,src='+str(root/'server.mjs')+',dst=/app/server.mjs,readonly','-e','PORT=3000','-e','MARKER=original','node:24-alpine','node','/app/server.mjs']);containers.add(old)
  engine=a.Engine();a.wait_health(old,'hub');original=a.inspect(old)
  state={'hub':original,'label':{'Name':'/unused-label'},'switches':[],'override_existed':True}
  (recovery/'compose.override.original').write_text('original-compose')
  (root/'compose.override.yaml').write_text('modified-compose')
  with patch.object(a,'ROOT',root):
   newer=a.replace(engine,original,a.spec_for(original,{'MARKER':'updated'}),'first',state,recovery/'state.json');containers.add(newer);a.wait_health(newer,'hub')
   assert 'MARKER=updated' in a.inspect(newer)['Config']['Env']
   assert run(['exec',newer,'cat','/data/sentinel'])=='preserved-data'
   a.restore(engine,state,recovery)
   assert a.inspect(name)['Id']==old
   assert (root/'compose.override.yaml').read_text()=='original-compose'
   print('PASS real Docker: replacement, security/volume preservation and rollback to retained container')
   original=a.inspect(name);state={'hub':original,'label':{'Name':'/unused-label'},'switches':[],'override_existed':True}
   newer=a.replace(engine,original,a.spec_for(original,{'MARKER':'updated-again'}),'second',state,recovery/'state.json');containers.add(newer);a.wait_health(newer,'hub');run(['rm',old]);containers.discard(old)
   a.restore(engine,state,recovery);restored=a.inspect(name);containers.add(restored['Id'])
   assert 'MARKER=original' in restored['Config']['Env']
   assert run(['exec',name,'cat','/data/sentinel'])=='preserved-data'
   print('PASS real Docker: rollback recreates original immutable image/config after old container cleanup')
   original=a.inspect(name);state={'hub':original,'label':{'Name':'/unused-label'},'switches':[],'override_existed':True}
   class Failing:
    def create(self,*args):raise RuntimeError('injected create failure')
   try:a.replace(Failing(),original,a.spec_for(original),'failure',state,recovery/'state.json')
   except RuntimeError:pass
   else:raise AssertionError('Expected injected failure')
   a.restore(engine,state,recovery)
   assert a.inspect(name)['State']['Running']
   print('PASS real Docker: failed creation restores the stopped/renamed original container')
finally:
 for container in containers:subprocess.run(['docker','rm','-f',container],capture_output=True)
 subprocess.run(['docker','rm','-f',name],capture_output=True)
 subprocess.run(['docker','network','rm',network],capture_output=True)
 subprocess.run(['docker','volume','rm',volume],capture_output=True)
