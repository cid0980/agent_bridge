import sys
import tempfile
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from companion_state import Companion
import bridge_v3 as bridge
from fastapi.testclient import TestClient


class DesktopTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.old=bridge.COMPANION
        self.c=bridge.COMPANION=Companion(self.tmp.name)
        self.client=TestClient(bridge.app,headers={'X-Bridge-Token':bridge.TOKEN})

    def tearDown(self):
        bridge.COMPANION=self.old
        self.client.close()
        self.tmp.cleanup()

    def test_urgent(self):
        i=self.c.add('wait',urgent=True)
        r=self.client.get('/health')
        self.assertEqual(r.headers['X-Chat-Unread'],'1')
        self.assertEqual(r.json()['attention']['priority'],'urgent')
        self.assertEqual(self.client.post('/run',json={'command':'echo test'}).status_code,409)
        self.assertEqual(self.client.post('/chat/ack',json={'ids':[i]}).status_code,400)
        self.assertFalse(self.c.resume())
        self.assertTrue(self.client.get('/chat/unread').json()['messages'][0]['delivered'])
        self.assertTrue(self.client.post('/chat/ack',json={'ids':[i]}).json()['ok'])
        self.assertFalse(self.client.post('/chat/resume',json={}).json()['ok'])
        self.assertTrue(self.c.held)
        self.assertTrue(Companion(self.tmp.name).held)
        self.assertTrue(self.c.resume())

    def test_chat(self):
        i=self.c.add('hello')
        self.assertNotIn('attention',TestClient(bridge.app).get('/health').json())
        self.assertEqual(TestClient(bridge.app).get('/chat/unread').status_code,401)
        self.assertEqual(self.client.get('/chat/unread').json()['messages'][0]['id'],i)
        self.client.post('/chat/ack',json={'ids':[i]})
        self.client.post('/chat/reply',json={'text':'hello back'})
        self.assertEqual(self.c.settings()['replies'],1)
        self.assertEqual(self.c.retrieve(True,True)[1]['text'],'hello back')
        self.assertEqual(self.c.settings()['replies'],0)
        self.c.clear();self.assertEqual(self.c.messages,[])

    def test_tasks(self):
        for s in ['working','working','working','done','done']:
            self.assertTrue(self.client.post('/agent/status',json={'state':s}).json()['ok'])
            if s=='working':self.assertEqual(self.c.events,[1])
        self.assertEqual(self.c.events,[5])
        self.c.hold(); self.c.call_changed(True); self.c.call_changed(False)
        self.assertTrue(self.c.held)
        self.c.hold(True);self.c.clear();self.assertEqual(self.c.state,'stopped')

    def test_settings(self):
        self.assertTrue(self.client.post('/companion/settings',json={'volume':20}).json()['ok'])
        self.assertEqual(self.c.options['volume'],20)
        self.assertEqual(self.client.post('/companion/settings',json={'volume':101}).status_code,400)
        self.assertEqual(len(self.client.get('/companion/settings').json()['reactions']),13)
        self.assertEqual(self.client.post('/companion/quit',json={}).status_code,403)

if __name__=='__main__':unittest.main()
