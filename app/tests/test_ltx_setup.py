"""LTX-only setup must not fetch MiniMax weights or node packs."""
from pathlib import Path
from unittest.mock import patch
import asyncio, json, sys, tempfile, unittest, zipfile, hashlib
sys.path.insert(0,str(Path(__file__).parents[1]))
import catalog, engine, server, ltx
class SetupTests(unittest.IsolatedAsyncioTestCase):
    def test_independent_plan(self):
        self.assertEqual(catalog.roles_for(["ltx"]),[])
        self.assertEqual(catalog.roles_for(["ltx","video"]),catalog.roles_for(["video"]))
        self.assertEqual([p["name"] for p in catalog.node_packs_for(["ltx"])],["ComfyUI-GGUF","ComfyUI-LTX2.5-MSR"])
        self.assertNotIn("ComfyUI-GGUF",[p["name"] for p in catalog.node_packs_for(["video"])])
        class Dummy:
            config={"modes":["ltx"]};auto_modes={"refs","video","ideogram"}
        self.assertEqual(server.App.modes(Dummy()),["ltx"])
    async def test_setup_info(self):
        class App:
            config={"install_dir":"D:/Workspace","engine":"managed"}
            installer=None;setup_log=[]
        class Request:query={"modes":"ltx","profile":"lite"}
        hardware={"nvidia":True,"gpu":"Test","vram_gb":8,"ram_gb":32,"driver":600,"disk_free_gb":100,"compute_cap":8.9}
        with patch.object(engine,"detect_hardware",return_value=hardware),patch.object(engine,"find_installs",return_value=[]):
            data=json.loads((await server.App.h_setup_info(App(),Request())).text)
        self.assertEqual(data["modes"],["ltx"]);self.assertEqual(data["plan"],[])
        self.assertEqual(data["download_bytes"],catalog.COMFY_SIZE)
        self.assertTrue(data["ltx_profile_gb"]["q2"]<data["ltx_profile_gb"]["q4"])
    async def test_existing_gguf_pack_reused_without_download(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);nodes=root/"ComfyUI/custom_nodes";nodes.mkdir(parents=True)
            for pack in catalog.node_packs_for(["ltx"]):
                dest=nodes/(pack["name"]+"-main");dest.mkdir()
                for filename in pack["required_files"]:(dest/filename).write_text("test")
            class Installer:
                def __init__(self):self.events=[]
                async def step(self,*a,**kw):self.events.append((a,kw))
                async def download(self,*a,**kw):raise AssertionError("No download for existing GGUF")
            inst=Installer()
            with patch.object(engine,"ensure_ltx_gguf"):
                await engine.Installer.install_nodes(inst,root,["ltx"])
            self.assertEqual(len(inst.events),3)
            self.assertIn("ComfyUI-GGUF",inst.events[0][1]["label"])
    def test_node_archive_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            d=Path(tmp);nodes=d/"custom_nodes";nodes.mkdir();z=d/"pack.zip"
            pack={"name":"test","commit":"abc","ltx_safe":True,"required_files":("nodes.py",),"sha_files":{"nodes.py":hashlib.sha256(b"pass").hexdigest()}}
            for name,payload in [("test-abc/../escape.py",b"pass"),("test-abc/nodes.py",b"bad")]:
                with zipfile.ZipFile(z,"w") as f:f.writestr(name,payload)
                with self.assertRaises(RuntimeError):engine.extract_ltx_node_pack(z,nodes,pack)
                self.assertEqual(list(nodes.iterdir()),[])
            with zipfile.ZipFile(z,"w") as f:f.writestr("test-abc/nodes.py",b"pass")
            dest=engine.extract_ltx_node_pack(z,nodes,pack)
            self.assertTrue(engine.node_pack_present(nodes,pack))
            with self.assertRaises(RuntimeError):engine.extract_ltx_node_pack(z,nodes,pack)
            self.assertEqual((dest/"nodes.py").read_bytes(),b"pass")
    async def test_missing_node_help_and_target(self):
        classes=["UnetLoaderGGUF","ComfyUILTX25MSRICLoRALoader","ComfyUILTX25MSRMultiReferenceGuide","LTXVLatentUpsampler"]
        rows=ltx.node_help(classes)
        self.assertEqual([x["key"] for x in rows],["gguf","msr","native"])
        self.assertTrue(rows[0]["auto"] and rows[1]["auto"] and not rows[2]["auto"])
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/"main.py").touch();(root/"comfy").mkdir();(root/"custom_nodes").mkdir()
            class App:
                comfy="http://127.0.0.1:8188";config={"engine":"external"}
                def rh(self):return False
            with patch.object(ltx,"_infos",return_value={}):
                plan=await ltx.ltx_node_plan(App(),"msr",str(root))
            self.assertEqual(plan["nodes_dir"],str(root/"custom_nodes"))
            self.assertTrue(plan["local"] and plan["auto"] and not plan["loaded"])
            App.comfy="http://192.0.2.1:8188"
            plan=await ltx.ltx_node_plan(App(),"msr",str(root))
            self.assertFalse(plan["local"]);self.assertEqual(plan["nodes_dir"],"")
    async def test_navigation_recovery_waits_for_archive_and_returns_saved_results(self):
        class Library:
            items=[{"id":"saved","mode":"ltx","prompt_id":"done"},{"id":"unrelated","mode":"video","prompt_id":"other"}]
        class App:
            jobs={"running":{"meta":{"mode":"ltx"}},"other":{"meta":{"mode":"video"}}}
            _generation_clocks={"archiving":object()}
            library=Library()
            def public(self,item):return item
        class Request:
            async def json(self):return {"ids":["done","archiving","running"]}
        result=json.loads((await server.App.h_ltx_navigation_status(App(),Request())).text)
        self.assertEqual(result["active"],["archiving","running"])
        self.assertEqual(list(result["results"]),["done"])
        self.assertEqual(result["results"]["done"]["id"],"saved")
if __name__=="__main__":unittest.main()
