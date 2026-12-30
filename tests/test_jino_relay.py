import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts/i8'))
import jino_relay as relay


class Relay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.token = 'd'*32
        self.folder = self.root/self.token
        self.folder.mkdir(mode=0o700)
        os.mkfifo(self.folder/'heartbeat',0o600)
        (self.folder/'request.json').write_text(json.dumps(
            dict(mode='window',boot='fixture',started=1,budget=180)))
        self.addCleanup(patch.stopall)
        patch.object(relay,'ROOT',self.root).start()
        patch.object(relay.time,'monotonic',return_value=5).start()
        patch.object(relay.os,'getuid',return_value=0).start()
        stat = Path.lstat
        def owner(path):
            result = stat(path)
            if path in (self.root,self.folder):
                fields = list(result)
                fields[4] = 0
                return os.stat_result(fields)
            return result
        patch.object(Path,'lstat',owner).start()
        read = Path.read_text
        patch.object(Path,'read_text',lambda path:'fixture' if path.name=='boot_id' else read(path)).start()
        patch.object(relay.select,'select',return_value=([1],[],[])).start()

    def exchange(self, commands):
        def ready(token):
            self.assertEqual(token,self.token)
            (self.folder/'state.json').write_text('{"phase":"ready"}')
        with patch.object(relay,'launch',side_effect=ready), \
                patch.object(sys,'stdin',io.StringIO(commands)), \
                patch.object(sys,'stdout',io.StringIO()):
            relay.relay(self.token)

    def test_single_use_and_default_return(self):
        self.exchange('beat\nreturn\n')
        self.assertTrue((self.folder/'return').exists())
        self.assertFalse((self.folder/'confirm').exists())
        with self.assertRaises(RuntimeError):
            self.exchange('beat\n')

    def test_early_confirm_rejected(self):
        with self.assertRaises(RuntimeError):
            self.exchange('beat\nbeat\nconfirm\n')
        self.assertFalse((self.folder/'confirm').exists())

    def test_confirmation_only_for_current_window(self):
        self.exchange('beat\n'*4+'confirm\n')
        self.assertEqual((self.folder/'confirm').read_text(),self.token)
