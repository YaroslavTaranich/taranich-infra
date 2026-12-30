import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'scripts/i8'))
from jino_guard import Edge, trial


class GuardTest(unittest.TestCase):
    def setUp(self):
        self.edge = Edge('a'*64, 'b'*64, 'c'*64)
        self.running = {self.edge.nginx, self.edge.companion}
        self.mutations = []
        self.events = []
        self.reader, self.writer = os.pipe()
        self.addCleanup(os.close, self.reader)
        self.addCleanup(os.close, self.writer)
        os.write(self.writer, b'alive')
        self.policy = 'no'

    def docker(self, action, *args):
        cid = args[-1]
        if action == 'inspect':
            return cid+' '+str(cid in self.running).lower()+' '+self.policy
        self.mutations.append((action, cid))
        if action == 'stop':
            self.running.remove(cid)
        else:
            self.assertEqual(action, 'start')
            self.running.add(cid)

    def exercise(self, **kw):
        args = dict(edge=self.edge, docker=self.docker, probe=lambda _: True,
                    heartbeat=self.reader, notify=self.events.append,
                    decision=lambda: 'hold', started=time.monotonic())
        args.update(kw)
        return trial(**args)

    def restored(self):
        self.assertEqual(self.running, {self.edge.nginx, self.edge.companion})
        self.assertEqual(self.mutations[-2:], [('start', self.edge.nginx),
                                               ('start', self.edge.companion)])

    def test_bad_identity(self):
        for name in ('a'*64, 'candidate', 'c'*12):
            with self.assertRaises(ValueError):
                Edge(self.edge.nginx, self.edge.companion, name)

    def test_no_mutation_for_restart_or_stale_window(self):
        self.policy = 'always'
        with self.assertRaises(RuntimeError):
            self.exercise()
        self.policy = 'no'
        with self.assertRaises(RuntimeError):
            self.exercise(started=time.monotonic()-181)
        self.assertFalse(self.mutations)

    def test_start_error(self):
        def fail(action, *args):
            if action == 'start' and args[-1] == self.edge.caddy:
                raise RuntimeError('start failure')
            return self.docker(action, *args)
        with self.assertRaisesRegex(RuntimeError, 'start failure'):
            self.exercise(docker=fail)
        self.restored()

    def test_lease_loss(self):
        self.assertEqual(self.exercise(lease=.05), 'lease')
        self.restored()

    def test_lost_probe(self):
        self.assertEqual(self.exercise(probe=lambda side: side=='nginx'), 'caddy')
        self.restored()

    def test_early_confirm(self):
        self.assertEqual(self.exercise(decision=lambda:'confirm'), 'invalid-decision')
        self.restored()

    def test_confirmation_stays_frozen(self):
        self.assertEqual(self.exercise(decision=lambda:'confirm' if 'ready' in self.events else 'hold'),
                         'confirmed-frozen')
        self.assertEqual(self.running, {self.edge.caddy})

    def test_deadline_beats_confirmation(self):
        with patch('jino_guard.time.monotonic', return_value=10) as clock:
            def decide():
                if 'ready' in self.events:
                    clock.return_value = 191
                    return 'confirm'
                return 'hold'
            self.assertEqual(self.exercise(decision=decide), 'deadline')
        self.restored()
