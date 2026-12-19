import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location('activate',Path(__file__).with_name('activate.py'))
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)


class ConfigurationTests(unittest.TestCase):
    def test_mount_override_preserves_volumes_security_networks_and_environment(self):
        info={'Id':'f'*64,'Image':'sha256:abc','Name':'/hub','Config':{'Image':'mutable:tag','Hostname':'f'*12,'Env':['KEEP=one','SECRET=synthetic'],'Cmd':['node','old.mjs'],'User':'1000:1000'},'HostConfig':{'NetworkMode':'test','Binds':['old:/appdata'],'ReadonlyRootfs':True,'SecurityOpt':['no-new-privileges'],'Memory':268435456,'Tmpfs':{'/tmp':'rw,size=16m'},'AutoRemove':False},'Mounts':[{'Type':'volume','Name':'existing-db','Destination':'/appdata','RW':True},{'Type':'bind','Source':'/old-code','Destination':'/release','RW':False,'Propagation':'rprivate'}],'NetworkSettings':{'Networks':{'test':{'Aliases':['hub','f'*12]}}}}
        before=copy.deepcopy(info)
        result=a.spec_for(info,{'HUB_SSO_CLIENTS':'synthetic-config'},{'/hub-sso':Path('/new-code')},['node','/hub-sso/server.mjs'])
        self.assertEqual(info,before)
        self.assertEqual(result['Image'],'sha256:abc')
        self.assertNotIn('Hostname',result)
        self.assertEqual(result['HostConfig']['Memory'],268435456)
        self.assertTrue(result['HostConfig']['ReadonlyRootfs'])
        self.assertIn('SECRET=synthetic',result['Env'])
        self.assertEqual(result['NetworkingConfig']['EndpointsConfig']['test']['Aliases'],['hub'])
        mounts={m['Target']:m for m in result['HostConfig']['Mounts']}
        self.assertEqual(mounts['/appdata']['Source'],'existing-db')
        self.assertFalse(mounts['/appdata']['ReadOnly'])
        self.assertTrue(mounts['/hub-sso']['ReadOnly'])

    def test_compose_candidate_keeps_unrelated_service_and_literal_dollars(self):
        old={'name':'example','services':{'app':{'image':'label','environment':{'KEEP':'literal$value'},'volumes':[{'type':'volume','source':'data','target':'/data'}]},'proxy':{'image':'proxy','environment':{'TOKEN':'literal$token'}}},'volumes':{'data':{}}}
        result=a.compose_candidate(old,{'/run/config.json':Path('/private/config.json')},'/run/config.json')
        self.assertEqual(old['services']['app']['environment'],{'KEEP':'literal$value'})
        self.assertEqual(result['services']['proxy'],old['services']['proxy'])
        self.assertEqual(result['services']['app']['environment']['KEEP'],'literal$value')
        self.assertEqual(result['services']['app']['environment']['LABEL_HUB_CONFIG'],'/run/config.json')
        self.assertEqual(result['services']['app']['volumes'][0]['source'],'data')

    def test_invalid_network_modes_abort_before_replacement(self):
        info={'Id':'a'*64,'Image':'i','Config':{},'HostConfig':{'NetworkMode':'container:other'},'Mounts':[],'NetworkSettings':{'Networks':{}}}
        with self.assertRaises(RuntimeError):a.spec_for(info)

    def test_command_diagnostics_are_private_and_not_embedded_in_the_error(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);(root/'deploy').mkdir()
            with patch.object(a,'ROOT',root):
                with self.assertRaises(RuntimeError) as captured:
                    a.run([sys.executable,'-c',"import sys;sys.stderr.write('synthetic-private-detail');sys.exit(1)"])
            self.assertNotIn('synthetic-private-detail',str(captured.exception))
            log=root/'deploy/hub-sso-diagnostics.log'
            self.assertIn('synthetic-private-detail',log.read_text())
            self.assertEqual(log.stat().st_mode&0o777,0o600)


if __name__=='__main__':unittest.main()
