import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts'))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts/i8'))
import jino_service as svc


class Recovery(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name)
        self.token = 'e'*32
        self.edge = svc.Edge('a'*64, 'b'*64, 'c'*64)
        data = json.dumps(dict(mode='window',edge=vars(self.edge),
                               stores=dict(postgres='1'*64,api='2'*64,new_db='3'*64,
                                           new_api='4'*64,pgadmin='5'*64))).encode()
        (self.path/'request.json').write_bytes(data)
        self.digest = hashlib.sha256(data).hexdigest()

    def restart(self, phase, changed=False):
        (self.path/'state.json').write_text(json.dumps(dict(phase=phase,digest=self.digest)))
        if changed:
            (self.path/'request.json').write_bytes((self.path/'request.json').read_bytes()+b' ')
        svc.worker(self.path, self.token)

    def test_current_identity(self):
        for name in ('first','second'):
            (self.path/name).mkdir()
        link = self.path/'current'
        link.symlink_to('first')
        initial = svc.current_links([link])
        link.unlink()
        with self.assertRaises(RuntimeError):
            svc.current_links([link])
        link.symlink_to('second')
        self.assertNotEqual(initial,svc.current_links([link]))

    def test_committed_and_finished_are_inert(self):
        with patch.object(svc, 'docker', side_effect=AssertionError) as docker:
            for phase in ('confirmed-frozen','preflight','recovered','manual','deadline','ssh'):
                self.restart(phase)
            docker.assert_not_called()

    def test_recovery_only_once(self):
        with patch.object(svc, 'verify', return_value=80), patch.object(svc, 'recover') as recover:
            self.restart('ready')
            svc.worker(self.path, self.token)
            recover.assert_called_once()
            self.assertEqual(json.loads((self.path/'state.json').read_text())['phase'],'recovered')

    def test_partial_freeze_recovers_writers(self):
        with patch.object(svc,'verify', return_value=80), patch.object(svc,'recover') as recover:
            self.restart('freezing')
            self.assertEqual(recover.call_args.args[2].writers, ['api','pgadmin'])

    def test_changed_request_rejected(self):
        with patch.object(svc, 'recover') as recover:
            with self.assertRaises(RuntimeError):
                self.restart('armed', changed=True)
            recover.assert_not_called()

    def test_lab_cannot_select_real_nginx(self):
        item = dict(Id=self.edge.nginx, Name='/nginx-proxy',
                    HostConfig={'RestartPolicy':{'Name':'no'}}, Config={'Labels':{}})
        with patch.object(svc, 'docker', return_value=json.dumps([item])):
            with self.assertRaises(RuntimeError):
                svc.verify(self.edge,'lab',self.token)

    def test_failed_probe_holds_companion(self):
        with patch.object(svc, 'docker', return_value='false') as cmd, \
                patch.object(svc.time,'monotonic',side_effect=[0,20]):
            with self.assertRaises(RuntimeError):
                svc.recover(self.edge,lambda _:False)
            self.assertFalse(any(c.args==('start',self.edge.companion) for c in cmd.call_args_list))
