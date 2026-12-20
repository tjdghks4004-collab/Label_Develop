import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

base=Path(__file__).parent

def load(name):
    spec=importlib.util.spec_from_file_location(name,base/(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

m=load('activate_work_access')
a=load('activate')


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.stage=self.root/'releases/work-access-test';self.source=self.root/'old-hub'
        self.stage.mkdir(parents=True);self.source.mkdir()
        self.versions={}
        for name in ('server.mjs','store.mjs','public/admin-ui.mjs','public/admin.html','public/style.css','account-policy.mjs'):
            old=self.source/name;old.parent.mkdir(parents=True,exist_ok=True);old.write_text('original '+name)
            new=self.stage/'hub'/name;new.parent.mkdir(parents=True,exist_ok=True)
            changed=name not in ('public/style.css','account-policy.mjs')
            new.write_text(('updated ' if changed else 'original ')+name)
            if changed:self.versions[name]=m.digest(old)
        for name in ('public/work-access-ui.mjs','public/work-access.css'):
            (self.stage/'hub'/name).write_text('new feature')
        self.original_main=hashlib.sha256(b'original main').hexdigest()
        for name in ('backend/main.py','backend/hub_admin.py','backend/worker.py','web/app.js'):
            path=self.stage/'label'/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('candidate '+name)
        self.metadata={'hubId':'hub-id','labelId':'label-id','hubSource':str(self.source),
                       'hubVersions':self.versions,'labelMainVersion':self.original_main,
                       'candidateVersions':{str(p.relative_to(self.stage)):m.digest(p) for p in self.stage.rglob('*') if p.is_file()}}
        (self.stage/'checked.json').write_text(json.dumps(self.metadata))
        self.expected={str(p.relative_to(self.stage/'label')):m.digest(p) for p in (self.stage/'label').rglob('*') if p.is_file()}
        self.expected.pop('backend/hub_admin.py');self.expected['backend/main.py']=self.original_main
        self.h=SimpleNamespace(run=Mock(side_effect=[self.original_main,json.dumps(self.expected)]))
        self.hub={'Id':'hub-id','Mounts':[{'Destination':'/hub-sso','Source':str(self.source)}]};self.label={'Id':'label-id'}

    def tearDown(self):self.tmp.cleanup()

    def test_verified_candidate_and_all_current_sources_match(self):
        source,metadata=m.verify_stage(self.h,self.root,self.stage,self.hub,self.label)
        self.assertEqual(source,self.source);self.assertEqual(metadata,self.metadata)

    def test_live_unpatched_asset_drift_is_rejected(self):
        (self.source/'public/style.css').write_text('newer live design')
        with self.assertRaisesRegex(RuntimeError,'asset changed'):
            m.verify_stage(self.h,self.root,self.stage,self.hub,self.label)

    def test_candidate_tampering_is_rejected(self):
        (self.stage/'label/backend/hub_admin.py').write_text('different candidate')
        with self.assertRaisesRegex(RuntimeError,'Candidate changed'):
            m.verify_stage(self.h,self.root,self.stage,self.hub,self.label)

    def test_changed_business_backend_or_frontend_requires_restage(self):
        self.expected['web/app.js']='newer live hotfix'
        self.h.run=Mock(side_effect=[self.original_main,json.dumps(self.expected)])
        with self.assertRaisesRegex(RuntimeError,'source changed'):
            m.verify_stage(self.h,self.root,self.stage,self.hub,self.label)

    def test_container_replacement_requires_restage(self):
        with self.assertRaisesRegex(RuntimeError,'container changed'):
            m.verify_stage(self.h,self.root,self.stage,{**self.hub,'Id':'different'},self.label)

    def test_rollback_restores_and_removes_release_pointers(self):
        recovery=self.root/'backup';recovery.mkdir();(self.root/'deploy').mkdir()
        old=self.root/m.POINTERS[0];old.write_text('old release')
        pointers=m.backup_pointers(self.root,recovery)
        old.write_text('new release');new=self.root/m.POINTERS[-1];new.write_text('new feature active')
        m.restore_pointers(self.root,recovery,pointers)
        self.assertEqual(old.read_text(),'old release');self.assertFalse(new.exists())

    def test_compose_retains_hotfix_mounts_and_configuration(self):
        effective={'services':{'app':{'image':'fixed-image','environment':{'LABEL_HUB_CONFIG':'/run/config'},'volumes':[{'type':'bind','source':'/original/business.py','target':'/app/backend/business.py','read_only':True}]},'proxy':{'image':'fixed-proxy'}}}
        mounts={'/app/backend/main.py':self.stage/'label/backend/main.py'}
        result=a.compose_candidate(effective,mounts,'/run/config')
        helper=SimpleNamespace(compose_candidate=a.compose_candidate,save_compose=a.save_compose,normalize_compose=a.normalize_compose,run=Mock(return_value=json.dumps(result)))
        m.make_compose(helper,self.root,effective,mounts,'/run/config',self.root/'candidate.yaml')
        result['services']['app']['volumes'][0]['source']='/replaced/business.py'
        helper.run=Mock(return_value=json.dumps(result))
        with self.assertRaisesRegex(RuntimeError,'hotfix mount'):
            m.make_compose(helper,self.root,effective,mounts,'/run/config',self.root/'candidate.yaml')

    def test_compose_rejects_unrelated_environment_or_proxy_changes(self):
        effective={'services':{'app':{'environment':{'LABEL_HUB_CONFIG':'/run/config'},'volumes':[]},'proxy':{'image':'original'}}}
        result=a.compose_candidate(effective,{},'/run/config');result['services']['proxy']['image']='changed'
        helper=SimpleNamespace(compose_candidate=a.compose_candidate,save_compose=a.save_compose,normalize_compose=a.normalize_compose,run=Mock(return_value=json.dumps(result)))
        with self.assertRaisesRegex(RuntimeError,'unrelated service'):
            m.make_compose(helper,self.root,effective,{},'/run/config',self.root/'candidate.yaml')
        result['services']['proxy']['image']='original';result['services']['app']['environment']['OTHER']='new'
        helper.run=Mock(return_value=json.dumps(result))
        with self.assertRaisesRegex(RuntimeError,'unrelated application'):
            m.make_compose(helper,self.root,effective,{},'/run/config',self.root/'candidate.yaml')


if __name__=='__main__':unittest.main()
