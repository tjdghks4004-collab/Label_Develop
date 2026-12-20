"""Regression for security_opt duplication when rendered Compose is reused."""
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

spec=importlib.util.spec_from_file_location('activate_compose',Path(__file__).with_name('activate.py'))
a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)


class ComposeMergeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('docker') or subprocess.run(['docker','compose','version'],capture_output=True).returncode:
            raise unittest.SkipTest('Docker Compose is needed for the real merge regression')

    def test_equivalent_security_options_validate_and_survive_default_compose_reload(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);base=root/'compose.yaml';overlay=root/'overlay.yaml';candidate=root/'candidate.yaml';bad=root/'bad.json'
            (root/'config.json').write_text('{}')
            base.write_text(json.dumps({'name':'sso-merge-regression','services':{
                'app':{'image':'node:24-alpine','security_opt':['no-new-privileges:true'],'cap_drop':['ALL'],
                       'command':['sh','-c','echo $$KEEP'],'environment':{'KEEP':'literal$$value'},
                       'volumes':[{'type':'volume','source':'data','target':'/data'}]},
                'proxy':{'image':'node:24-alpine','security_opt':['no-new-privileges:true']}},'volumes':{'data':{}}}))
            overlay.write_text(json.dumps({'services':{
                'app':{'security_opt':['no-new-privileges=true']},
                'proxy':{'security_opt':['no-new-privileges=true']}}}))
            def command(files):
                result=['docker','compose']
                for path in files:result+=['-f',str(path)]
                return result
            old=json.loads(subprocess.check_output(command([base,overlay])+['config','--format','json'],text=True))
            bad.write_text(json.dumps(old))
            rejected=subprocess.run(command([base,bad])+['config','--quiet'],capture_output=True,text=True)
            self.assertNotEqual(rejected.returncode,0)
            self.assertIn('security_opt',rejected.stderr)
            model=a.compose_candidate(old,{'/run/sso.json':root/'config.json'},'/run/sso.json')
            a.save_compose(candidate,model)
            subprocess.run(command([base,candidate])+['config','--quiet'],check=True,capture_output=True)
            new=json.loads(subprocess.check_output(command([base,candidate])+['config','--format','json'],text=True))
            old=a.normalize_compose(old);new=a.normalize_compose(new)
            self.assertEqual(old['services']['proxy'],new['services']['proxy'])
            before=copy.deepcopy(old['services']['app']);after=copy.deepcopy(new['services']['app'])
            before.pop('volumes');after.pop('volumes');after['environment'].pop('LABEL_HUB_CONFIG')
            self.assertEqual(before,after)
            self.assertEqual(new['services']['app']['security_opt'],['no-new-privileges:true'])
            self.assertEqual(new['services']['app']['cap_drop'],['ALL'])
            shutil.copy2(candidate,root/'compose.override.yaml')
            reloaded=json.loads(subprocess.check_output(['docker','compose','config','--format','json'],cwd=root,text=True))
            self.assertEqual(a.normalize_compose(reloaded),new)

    def test_security_delimiters_inside_values_and_ordered_arguments_are_preserved(self):
        self.assertEqual(a.security_option('seccomp:profile=one.json'),'seccomp:profile=one.json')
        self.assertEqual(a.security_option('label=level:s0:c1,c2'),'label:level:s0:c1,c2')
        model={'services':{'app':{'security_opt':['no-new-privileges:true','no-new-privileges=true'],
                                'command':['value','value'],'entrypoint':['one','one'],'cap_drop':['ALL','ALL']}}}
        original=copy.deepcopy(model);normalized=a.normalize_compose(model)
        self.assertEqual(model,original)
        self.assertEqual(normalized['services']['app']['security_opt'],['no-new-privileges:true'])
        self.assertEqual(normalized['services']['app']['cap_drop'],['ALL'])
        self.assertEqual(normalized['services']['app']['command'],['value','value'])
        self.assertEqual(normalized['services']['app']['entrypoint'],['one','one'])

    def test_conflicting_privilege_flag_is_rejected_instead_of_silently_reordered(self):
        with self.assertRaises(RuntimeError):
            a.normalize_compose({'services':{'app':{'security_opt':['no-new-privileges:true','no-new-privileges:false','no-new-privileges=true']}}})
        model={'services':{'app':{'security_opt':['apparmor:one','apparmor:two','apparmor=one']}}}
        self.assertEqual(a.normalize_compose(model)['services']['app']['security_opt'],['apparmor:two','apparmor:one'])


if __name__=='__main__':unittest.main()
