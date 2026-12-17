"""Exercise real controlling-terminal input, including a noninteractive stdin."""
import errno
import importlib.util
import os
from pathlib import Path
import pty
import select
import subprocess
import sys
import termios
import time
import unittest

MODULE = Path(__file__).with_name('bootstrap_owner.py').resolve()
IMPORT = f"import importlib.util; s=importlib.util.spec_from_file_location('bootstrap',{str(MODULE)!r}); m=importlib.util.module_from_spec(s); s.loader.exec_module(m); "


class TerminalTests(unittest.TestCase):
    def test_id_and_hidden_password_work_with_heredoc_style_stdin(self):
        password = 'synthetic-terminal-test-password'
        child = IMPORT + "assert m.read_login_id()=='chosen-id'; a,b=m.read_password_pair(); assert a==b==" + repr(password) + "; print('TERMINAL_TEST_OK',flush=True)"
        pid, fd = pty.fork()
        if pid == 0:
            devnull = os.open(os.devnull,os.O_RDONLY)
            os.dup2(devnull,0)
            os.close(devnull)
            os.execv(sys.executable,[sys.executable,'-c',child])
        transcript = bytearray()
        alive = True
        try:
            def wait_for(text):
                end = time.monotonic()+10
                while text.encode() not in transcript:
                    if time.monotonic()>=end:
                        self.fail('Terminal prompt timed out')
                    readable,_,_=select.select([fd],[],[],.1)
                    if readable:
                        try:chunk=os.read(fd,65536)
                        except OSError as error:
                            if error.errno==errno.EIO:self.fail('Terminal process ended before its prompt')
                            raise
                        if not chunk:self.fail('Terminal closed before its prompt')
                        transcript.extend(chunk)
            wait_for('HUB login ID')
            os.write(fd,b'Chosen-ID\n')
            wait_for('New HUB password')
            self.assertFalse(termios.tcgetattr(fd)[3]&termios.ECHO)
            os.write(fd,password.encode()+b'\n')
            wait_for('Repeat new HUB password')
            self.assertFalse(termios.tcgetattr(fd)[3]&termios.ECHO)
            os.write(fd,password.encode()+b'\n')
            wait_for('TERMINAL_TEST_OK')
            self.assertTrue(termios.tcgetattr(fd)[3]&termios.ECHO)
            _,status=os.waitpid(pid,0)
            alive=False
            self.assertEqual(os.waitstatus_to_exitcode(status),0)
            self.assertNotIn(password.encode(),transcript)
        finally:
            os.close(fd)
            if alive:
                try:os.kill(pid,9)
                except ProcessLookupError:pass
                os.waitpid(pid,0)

    def test_missing_controlling_terminal_fails_before_password_input(self):
        process=subprocess.run([sys.executable,'-c',IMPORT+'m.read_password_pair()'],stdin=subprocess.DEVNULL,capture_output=True,text=True,start_new_session=True)
        self.assertNotEqual(process.returncode,0)
        self.assertNotIn('Warning: Password input may be echoed',process.stderr)


if __name__=='__main__':unittest.main()
