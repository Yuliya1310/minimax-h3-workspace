import asyncio,sys,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock,patch
from aiohttp import web
sys.path.insert(0,str(Path(__file__).parents[1]))
import quant_runtime as q
import server,errorhelp

PINS={'comfy-kitchen':'0.2.44','comfy-aimdo':'0.6.2'}
REQUIRED=['optimize_for_gemm','optimize_for_gemv']

class Diagnose(unittest.TestCase):
    def test_healthy_mismatch_absent_and_method(self):
        self.assertEqual(q.evaluate(PINS,REQUIRED,PINS,REQUIRED)['state'],'ready')
        old=q.evaluate(PINS,REQUIRED,{'comfy-kitchen':'0.2.30','comfy-aimdo':'0.6.2'},[])
        self.assertEqual(old['state'],'incompatible');self.assertEqual(old['specs'],['comfy-kitchen==0.2.44'])
        empty=q.evaluate(PINS,REQUIRED,{'comfy-kitchen':None,'comfy-aimdo':None},None)
        self.assertEqual(empty['state'],'incompatible');self.assertEqual(set(empty['specs']),{'comfy-kitchen==0.2.44','comfy-aimdo==0.6.2'})
        same_broken=q.evaluate(PINS,REQUIRED,PINS,[])
        self.assertEqual(same_broken['state'],'incompatible');self.assertEqual(same_broken['specs'],['comfy-kitchen==0.2.44'])
        self.assertEqual(q.evaluate(PINS,REQUIRED,PINS,None)['state'],'unknown')
        self.assertFalse(q.evaluate({},REQUIRED,{'comfy-kitchen':'0.2.30'},[])['repairable'])
    def test_pin_and_safe_repair(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'comfy').mkdir()
            (root/'requirements.txt').write_text('torch\ncomfy-kitchen==0.2.44\ncomfy-aimdo==0.6.2\nnot_allowed==8\n',encoding='utf8')
            (root/'comfy/model_prefetch.py').write_text('x.optimize_for_gemm(storage)\nx.optimize_for_gemv(storage)',encoding='utf8')
            self.assertEqual(q.declared_requirements(root),PINS)
            self.assertEqual(q.required_methods(root),REQUIRED)
        cmd=q.repair_args('python.exe',['comfy-kitchen==0.2.44','comfy-aimdo==0.6.2'])
        self.assertIn('--no-deps',cmd);self.assertIn('--only-binary=:all:',cmd);self.assertNotIn('torch',cmd)
        for spec in ['torch==2.0.1','comfy-kitchen @ https://example.test','--upgrade']:
            with self.assertRaises(ValueError):q.repair_args('python.exe',[spec])
    def test_actual_probe_on_isolated_fake_install(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'comfy').mkdir();site=root/'site';site.mkdir()
            (root/'requirements.txt').write_text('comfy-kitchen==0.2.44\ncomfy-aimdo==0.6.2\n',encoding='utf8')
            (root/'comfy/model_prefetch.py').write_text('x.optimize_for_gemm(y)\nx.optimize_for_gemv(y)',encoding='utf8')
            def write_dist(name,version):
                pkg=site/(name.replace('-','_')+'-'+version+'.dist-info');pkg.mkdir()
                (pkg/'METADATA').write_text('Metadata-Version: 2.1\nName: '+name+'\nVersion: '+version+'\n',encoding='utf8')
            write_dist('comfy-kitchen','0.2.30');write_dist('comfy-aimdo','0.6.2')
            pkg=site/'comfy_kitchen';(pkg/'tensor').mkdir(parents=True);(pkg/'__init__.py').write_text('')
            (pkg/'tensor/base.py').write_text('class QuantizedTensor: pass\n',encoding='utf8')
            env={**os.environ,'PYTHONPATH':str(site),'PYTHONUTF8':'1'}
            old=q.check(root,Path(sys.executable),env)
            self.assertEqual(old['state'],'incompatible',old);self.assertEqual(old['specs'],['comfy-kitchen==0.2.44'])
            (site/'comfy_kitchen-0.2.30.dist-info').rename(site/'comfy_kitchen-0.2.44.dist-info')
            (site/'comfy_kitchen-0.2.44.dist-info/METADATA').write_text('Metadata-Version: 2.1\nName: comfy-kitchen\nVersion: 0.2.44\n',encoding='utf8')
            (pkg/'tensor/base.py').write_text('class QuantizedTensor:\n    def optimize_for_gemm(self): pass\n    def optimize_for_gemv(self): pass\n',encoding='utf8')
            healthy=q.check(root,Path(sys.executable),env)
            self.assertEqual(healthy['state'],'ready',healthy)

    def test_graph_and_explanation(self):
        g=lambda name:{'1':{'class_type':'Loader','inputs':{'unet_name':name}}}
        self.assertTrue(q.graph_needs_runtime(g('ideogram_4.6_int8_convrot.safetensors')))
        self.assertTrue(q.graph_needs_runtime(g('fast_nvfp4.safetensors')))
        self.assertFalse(q.graph_needs_runtime(g('ltx-q4.gguf')))
        err="SamplerCustomAdvanced: 'QuantizedTensor' object has no attribute 'optimize_for_gemm'"
        self.assertIn('библиотеки квантования',errorhelp.explain(err))
        a=server.App.__new__(server.App)
        self.assertEqual(a.model_hint('ideogram',err),'')

class Repair(unittest.IsolatedAsyncioTestCase):
    async def test_guard_repair_and_confirmation(self):
        a=server.App.__new__(server.App)
        a.quant_repairing=False;a.jobs={};a.installer=None;a.ff_procs={};a.process=None
        a.comfy_busy=AsyncMock(return_value=False);a.note_error=Mock()
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve();py=root/'python.exe'
            target=(root,py,{},True)
            a.quant_runtime_target=AsyncMock(return_value=target)
            status=dict(q.evaluate(PINS,REQUIRED,{'comfy-kitchen':'0.2.30','comfy-aimdo':'0.6.2'},[]),root=str(root),python=str(py))
            a.quant_runtime_status=AsyncMock(return_value=status)
            with self.assertRaises(web.HTTPBadRequest):await a.require_quant_runtime()
            class Req:
                async def json(self):return {'confirmed':True,'root':str(root),'specs':['comfy-kitchen==0.2.44']}
            class Wrong:
                async def json(self):return {'confirmed':False,'root':str(root),'specs':[]}
            with self.assertRaises(web.HTTPBadRequest):await a.h_quant_runtime_repair(Wrong())
            a.jobs={'busy':{}}
            with self.assertRaises(web.HTTPConflict):await a.h_quant_runtime_repair(Req())
            a.jobs={}
            ready=dict(q.evaluate(PINS,REQUIRED,PINS,REQUIRED),root=str(root),python=str(py))
            with patch.object(server.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=b'ok',stderr=b'')) as pip,patch.object(q,'check',return_value=ready):
                r=await a.h_quant_runtime_repair(Req())
                self.assertEqual(r.status,200)
                args=pip.call_args.args[0]
                self.assertEqual(args[-1],'comfy-kitchen==0.2.44')
                self.assertIn('--no-deps',args)
                self.assertFalse(a.quant_repairing)
if __name__=='__main__':unittest.main()
