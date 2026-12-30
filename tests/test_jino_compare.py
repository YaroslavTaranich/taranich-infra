import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts/i8'))
import jino_compare as compare
import jino_observer as obs
import jino_guard as guard


class Inventory(unittest.TestCase):
    def sample(self, rows='1\n2\n2', called='true'):
        return compare.content("COPY public.a (id) FROM stdin;\n"+rows+
            "\n\\.\nCOPY public.empty (id) FROM stdin;\n\\.\n"+
            "SELECT pg_catalog.setval('public.a_id_seq', 2, "+called+");")

    def test_order_duplicates_empty_and_sequence(self):
        base = self.sample()
        self.assertEqual(len(base[0]),2)
        self.assertEqual(base,self.sample('2\n2\n1'))
        self.assertNotEqual(base,self.sample('1\n2'))
        self.assertNotEqual(base,self.sample(called='false'))

    def test_truncation(self):
        with self.assertRaises(RuntimeError):
            compare.content('COPY public.a (id) FROM stdin;\n42')

    def test_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            path = root/'a'
            path.write_bytes(b'one')
            first = compare.media(root,time.monotonic()+2)
            path.write_bytes(b'two')
            self.assertNotEqual(first,compare.media(root,time.monotonic()+2))
            (root/'b').symlink_to(path)
            with self.assertRaises(RuntimeError):
                compare.media(root,time.monotonic()+2)

    def test_any_drift(self):
        ids = dict(postgres='1'*64,api='2'*64,new_db='3'*64,new_api='4'*64)
        fence = compare.Fence(None,ids,projects=('x','y'),schema='fp')
        items = {}
        for key, project in [('postgres','x'),('api','x'),('new_db','y'),('new_api','y')]:
            dest, volume = ('/app/static','static-data') if key.endswith('api') else ('/var/lib/postgresql/data','pgdata')
            name = project+'_'+volume
            items[key] = dict(State={'Paused':False},Mounts=[
                dict(Destination=dest,Type='volume',Name=name,Source='/'+name)])
        fence.inspect = lambda:items
        left = ['fp',{'a':['row']},['seq'],{'file':'data'}]
        for i,name in enumerate(['schema','tables','sequences','media']):
            right = left.copy()
            right[i] = 'changed'
            with patch.object(compare,'snapshot',side_effect=[left,right]):
                with self.assertRaisesRegex(RuntimeError,name+' mismatch'):
                    fence.compare(time.monotonic()+2,False)

    def test_resume_does_not_require_candidate(self):
        ids = dict(postgres='1'*64,api='2'*64,new_db='3'*64,new_api='4'*64,pgadmin='5'*64)
        paused = {'api','pgadmin'}
        def cmd(op,*args):
            import json
            keys = [next(k for k,v in ids.items() if v==cid) for cid in args]
            self.assertTrue(set(keys) <= {'api','pgadmin'})
            if op=='unpause':
                paused.remove(keys[0])
                return
            items = []
            for k in keys:
                labels = {'com.docker.compose.project':compare.PROJECTS[0],
                          'com.docker.compose.service':k}
                items.append(dict(Id=ids[k],Config=dict(Labels=labels),
                                  State=dict(Running=True,Paused=k in paused)))
            return json.dumps(items)
        compare.Fence(cmd,ids).resume()
        self.assertFalse(paused)


class Protocol(unittest.TestCase):
    def test_only_three_external_passes_allow_confirmation(self):
        exchange = Mock(side_effect=['ready']*4)
        with patch.object(obs,'check_all') as external, patch.object(obs.time,'sleep'):
            obs.observe([], 'token',exchange,confirm=True)
        self.assertEqual([c.args[2] for c in external.call_args_list],[False,True,True,True])
        self.assertEqual([c.args[0] for c in exchange.call_args_list],['beat']*3+['confirm'])

    def test_external_error_forces_return(self):
        exchange = Mock(return_value='ready')
        with patch.object(obs,'check_all',side_effect=[None,TimeoutError]):
            with self.assertRaises(TimeoutError):
                obs.observe([], 'token',exchange,confirm=True)
        exchange.assert_called_with('return')

    def test_drift_after_freeze_prevents_start(self):
        edge = guard.Edge('a'*64,'b'*64,'c'*64)
        running = {edge.nginx,edge.companion}
        def docker(action,*args):
            cid = args[-1]
            if action=='inspect':
                return cid+' '+str(cid in running).lower()+' no'
            if action=='stop':
                running.remove(cid)
            else:
                self.assertNotEqual(cid,edge.caddy)
                running.add(cid)
        fence = Mock()
        fence.paused.return_value = set()
        fence.freeze.side_effect = RuntimeError('media mismatch')
        r,w = os.pipe()
        self.addCleanup(os.close,r)
        self.addCleanup(os.close,w)
        os.write(w,b'ok')
        with self.assertRaisesRegex(RuntimeError,'media mismatch'):
            guard.trial(edge,docker,lambda _:True,r,lambda _:None,lambda:'hold',
                        started=time.monotonic(),fence=fence)
        fence.resume.assert_called_once()
        self.assertEqual(running,{edge.nginx,edge.companion})
