import json
import subprocess
import sys
import unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
class SecurityTests(unittest.TestCase):
    def test_python_network_is_denied(self):
        code = "import sys;sys.path.insert(0,sys.argv[1]);import offline,socket;offline.install();\nfor f in [lambda:socket.socket(),lambda:socket.getaddrinfo('example.com',443),lambda:socket.create_connection(('127.0.0.1',80))]:\n try:f();raise AssertionError('rede permitida')\n except PermissionError:pass\nprint('bloqueado')"
        r = subprocess.run([sys.executable,'-c',code,str(ROOT/'backend')],capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn('bloqueado',r.stdout)
    def test_non_windows_job_noop(self):
        sys.path.insert(0,str(ROOT/'backend'))
        import winlimits
        if sys.platform != 'win32': self.assertIsNone(winlimits.attach_job())
    def test_main_local_defaults(self):
        main=(ROOT/'app'/'main.js').read_text()
        self.assertIn('selected.set(absolute, folder)',main)
        self.assertIn('outputDir: folder',main)
        self.assertIn('PYTHONUTF8',main)
        self.assertNotIn('env = { ...process.env',main)
        self.assertIn('verifyRuntime()',main)
        self.assertIn('nodeIntegration: false',main)
        self.assertIn('contextIsolation: true',main)
        self.assertIn('sandbox: true',main)
        self.assertIn('const active = new Map()',main)
        self.assertIn('while (active.size < concurrency)',main)
if __name__ == '__main__': unittest.main()
