import sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).parents[1]))
from generation_timing import RunClock, profile_key, samples_for

class Timing(unittest.TestCase):
    def test_all_phases_and_history(self):
        a=RunClock(0,8,'key',[])
        self.assertEqual(a.view(18)['queue'],10)
        self.assertIsNone(a.view(18)['eta'])
        a.event('load',20)
        a.event('encode',35)
        a.event('sample',40)
        a.event('sample',75,1,5)
        a.event('sample',85,2,5)
        self.assertEqual(a.view(85)['stage_eta'],30)
        self.assertIsNone(a.view(85)['eta'])
        a.event('sample',115,5,5)
        a.event('upscale',115)
        a.event('sample2',127)
        a.event('sample2',137,1,4)
        a.event('sample2',147,2,4)
        a.event('sample2',167,4,4)
        a.event('decode',167)
        a.event('save',181)
        a.event('archive',190)
        r=a.finish(200)
        self.assertEqual((r['total'],r['prepare'],r['queue'],r['execution']),(200,8,12,180))
        self.assertEqual(r['phases'][-1],{'key':'archive','seconds':10})
        self.assertTrue(r['trainable'])
        b=RunClock(0,8,'key',[r])
        self.assertEqual(b.view(10)['after_queue'],180)
        b.event('load',20)
        self.assertEqual(b.view(20)['eta'],180)
        b.event('encode',35);b.event('sample',40);b.event('sample',75,1,5);b.event('sample',95,2,5)
        # Live sampling pace changed to 20s per step; all following stages add 85 seconds.
        self.assertEqual(b.view(95)['eta'],145)
        self.assertEqual(b.view(96)['eta'],144)
        b.event('upscale',155);b.event('sample2',167)
        self.assertGreater(b.view(167)['eta'],0)
        # No misleading zero once a non-sampling phase exceeds its past time.
        c=RunClock(0,8,'key',[r]);c.event('load',20)
        self.assertIsNone(c.view(60)['eta'])
        self.assertEqual(len(samples_for([{'id':'x','prompt_id':'p','timing':r},{'id':'y','prompt_id':'p','timing':r}], 'key')),1)
        a=RunClock(0,1,'key',[]);a.event('archive',10);self.assertFalse(a.finish(11)['trainable'])
    def test_profile(self):
        a={'1':{'class_type':'KSampler','inputs':{'seed':1,'steps':8,'width':1024,'model_name':'m','prompt':'a'}}}
        b={'1':{'class_type':'KSampler','inputs':{'seed':2,'steps':8,'width':1024,'model_name':'m','prompt':'b'}}}
        self.assertEqual(profile_key(a,{},'local','gpu'),profile_key(b,{},'local','gpu'))
        b['1']['inputs']['steps']=9
        self.assertNotEqual(profile_key(a,{},'local','gpu'),profile_key(b,{},'local','gpu'))
        self.assertNotEqual(profile_key(a,{},'local'),profile_key(a,{},'cloud'))
class ServerTiming(unittest.IsolatedAsyncioTestCase):
    async def test_broadcast_and_persist_without_touching_old_results(self):
        import server, tempfile, json
        from types import SimpleNamespace
        from unittest.mock import patch
        old={'id':'old','prompt_id':'past','secs':123}
        fresh={'id':'new','prompt_id':'test'}
        events=[]
        class Browser:
            async def send_str(self,value):events.append(json.loads(value))
        app=server.App.__new__(server.App)
        app.config={}
        app.jobs={'test':{'prompt_id':'test','meta':{'mode':'ltx'},'stages':{}}}
        app.library=SimpleNamespace(items=[old,fresh],get=lambda id:next((x for x in (old,fresh) if x['id']==id),None),save=lambda:None)
        app.browsers=[Browser()]
        app.note_error=lambda msg: self.fail(msg)
        graph={'1':{'class_type':'KSampler','inputs':{'steps':4,'prompt':'secret prompt'}}}
        with tempfile.TemporaryDirectory() as folder,patch.object(server,'DATA_DIR',Path(folder)):
            await app.start_generation_clock('test',graph)
            self.assertEqual(events[-1]['stage'],'queued')
            await app.broadcast({'type':'stage','prompt_id':'test','stage':'load'})
            await app.broadcast({'type':'stage','prompt_id':'test','stage':'sample','step':1,'max':4})
            await app.broadcast({'type':'stage','prompt_id':'test','stage':'archive'})
            import asyncio
            await asyncio.sleep(.12)
            await app.broadcast({'type':'done','prompt_id':'test','item':dict(fresh)})
            self.assertEqual(old,{'id':'old','prompt_id':'past','secs':123})
            self.assertTrue(fresh['timing']['trainable'])
            self.assertIn('total',events[-1]['timing'])
            saved=(Path(folder)/'generation_timing.json').read_text()
            self.assertNotIn('secret prompt',saved)
            await app.start_generation_clock('test',graph)
            self.assertEqual(events[-1]['timing']['samples'],1)
            self.assertIsNotNone(events[-1]['timing']['after_queue'])
if __name__=='__main__':unittest.main()
