"""LTX-2.5 regression tests using the user's validated two-stage API graph."""
import json, sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1]))
import ltx, catalog

TEMPLATE=(Path(__file__).parents[1]/"graphsltx/distilled.json").read_text(encoding="utf8")

class LTXTests(unittest.TestCase):
    def test_msr_independent_images(self):
        template=(Path(__file__).parents[1]/"graphsltx/ingredients.json").read_text(encoding="utf8")
        for profile in ltx.PROFILES:
            p=ltx.params(dict(variant="ingredients",ref_method="msr",ref_background="2", profile=profile,kitchen="1",sound="0",seed="7"))
            refs={1:"person.png",2:"location.png",4:"prop.png"}
            names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
            self.assertIn("ltx_msr",names);self.assertIn("ltx_spatial",names);self.assertNotIn("ltx_ingredients",names)
            g,stages=ltx.graph_msr(template,p,names,ltx.msr_prompt("Image 1 @image1 meets @image4 in Image 2 @image2.",refs,2),refs)
            guide=g["ingredient_guide"]["inputs"]
            self.assertEqual(guide["pic1"],["msr_ref_1",0]);self.assertEqual(guide["pic2"],["msr_ref_4",0]);self.assertEqual(guide["background"],["msr_ref_2",0])
            self.assertEqual(g["ic_lora"]["class_type"],"ComfyUILTX25MSRICLoRALoader")
            self.assertEqual(g["prompt"]["inputs"]["value"],"Image 1 meets Image 2 in Image 3.")
            self.assertEqual(guide["msr_parameters"],["ic_lora",1])
            self.assertNotIn("repeat",g);self.assertNotIn("first",g);self.assertNotIn("audio_decode",g)
            self.assertEqual(g["crop_guides"]["inputs"]["latent"],["separate",0])
            self.assertEqual(g["video_latent"]["inputs"]["width"]*2,p["width"])
            self.assertEqual(g["video_latent"]["inputs"]["height"]*2,p["height"])
            self.assertEqual(g["msr_upscale"]["inputs"]["samples"],["crop_guides",2])
            self.assertEqual(g["msr_guide2"]["inputs"]["latent"],["msr_upscale",0])
            self.assertEqual(g["msr_guide2"]["inputs"]["pic1"],guide["pic1"])
            self.assertEqual(g["msr_guide2"]["inputs"]["background"],guide["background"])
            self.assertEqual(g["msr_joint2"]["inputs"]["audio_latent"],["separate",1])
            self.assertEqual(g["msr_guider2"]["inputs"]["model"],g["guider"]["inputs"]["model"])
            self.assertEqual(g["msr_sigmas2"]["inputs"]["sigmas"],"0.85, 0.7250, 0.4219, 0.0")
            self.assertEqual(g["decode"]["inputs"]["samples"],["msr_crop2",2])
            self.assertEqual(stages["msr_sample2"],"sample2")
            for node,n in g.items():
                for value in n["inputs"].values():
                    if isinstance(value,list) and len(value)==2 and isinstance(value[0],str):self.assertIn(value[0],g)
        with self.assertRaises(ValueError):ltx.msr_prompt("Walk @image3", {1:"a",2:"b"})
        with self.assertRaises(ValueError):ltx.msr_order({1:"a"},1)

    def test_filename_and_h264(self):
        prompts=[
            ("National Geographic documentary footage, cinematic natural realism. The weathered wooden boat glides across a lake toward the golden sunset.",("boat","sunset","lake")),
            ("Девушка идёт по горной дороге, вдали заснеженные вершины. Камера плавно движется.",("девушка","дорог","вершины")),
            ("A cat sleeps on a velvet sofa near a fireplace.",("cat","sofa","fireplace")),
            ("../../CON",("ltx",)),
        ]
        for prompt,keys in prompts:
            title=ltx.video_title(prompt)
            self.assertLessEqual(len(title),76)
            self.assertLessEqual(len(title.split("__")),3)
            self.assertTrue(all(c.isalnum() or c in "_-" for c in title))
            for k in keys:self.assertIn(k,title.lower(),(prompt,title))
        p=ltx.params({"seed":"123"})
        names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
        graph,_=ltx.graph_for(TEMPLATE,p,names,prompts[0][0])
        self.assertEqual(graph["75"]["inputs"]["format"],"mp4")
        self.assertEqual(graph["75"]["inputs"]["format.codec"],"h264")
        self.assertEqual(graph["75"]["inputs"]["filename_prefix"].rsplit("/",1)[-1],ltx.video_title(prompts[0][0]))

    def test_reference_display_tags(self):
        self.assertEqual(ltx.model_prompt("@image1\nA boat moves forward.",True),"A boat moves forward.")
        self.assertEqual(ltx.model_prompt("The boat in <Picture 1> drifts.",True),"The boat in the provided first frame drifts.")
        self.assertEqual(ltx.model_prompt("Starting from the exact opening frame @image1, a boat moves.",True),"Starting from the exact opening frame, a boat moves.")
        self.assertEqual(ltx.model_prompt("Starting from the source image <Picture 1>, a boat moves.",True),"Starting from the source image, a boat moves.")
        self.assertEqual(ltx.model_prompt("Начинаем с первого кадра @image1, камера движется.",True),"Начинаем с первого кадра, камера движется.")

        for text,first in (("@image1 boat",False),("@image2 boat",True),("@audio1 boat",True),("<Video 1> boat",True)):
            with self.assertRaises(ValueError):ltx.model_prompt(text,first)
        self.assertEqual(ltx.model_prompt("Text-to-video scene",False),"Text-to-video scene")
        self.assertEqual(ltx.model_prompt("Photorealistic footage of an Arctic fox (@image1) standing on snow.",True),"Photorealistic footage of an Arctic fox standing on snow.")
        self.assertEqual(ltx.model_prompt("A flower (@image1) begins to transform into a calla lily (@image2).",True,True),"A flower begins to transform into a calla lily.")


    def test_profiles_and_variants(self):
        for profile in ltx.PROFILES:
            for enhance in (False,True):
                for first in (None,"test.jpg"):
                    for sage in (False,True):
                        with self.subTest(profile=profile,enhance=enhance,first=first,sage=sage):
                            p=ltx.params(dict(profile=profile,enhance="1" if enhance else "0",sage="1" if sage else "0",seed="0"))
                            names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
                            graph,stages=ltx.graph_for(TEMPLATE,p,names,"Test scene",first)
                            for nid,n in graph.items():
                                for key,value in n["inputs"].items():
                                    if isinstance(value,list) and len(value)==2 and isinstance(value[0],str) and isinstance(value[1],int):
                                        self.assertIn(value[0],graph,(nid,key))
                            self.assertEqual(graph["398:339"]["inputs"]["noise_seed"],0)
                            self.assertEqual(graph["398:356"]["inputs"]["width"]*2,p["width"])
                            self.assertEqual(graph["398:356"]["inputs"]["height"]*2,p["height"])
                            self.assertEqual(graph["398:356"]["inputs"]["length"],p["frames"])
                            self.assertEqual(graph["398:384"]["class_type"],ltx.loader(ltx.PROFILES[profile][0])[0])
                            self.assertEqual("398:393" in graph,enhance)
                            self.assertEqual("395" in graph,bool(first))
                            self.assertEqual("ltx_sage" in graph,sage)
                            self.assertEqual(graph["398:397"]["inputs"]["sigmas"],json.loads(TEMPLATE)["398:397"]["inputs"]["sigmas"])
                            self.assertEqual(graph["398:396"]["inputs"]["sigmas"],json.loads(TEMPLATE)["398:396"]["inputs"]["sigmas"])
                            self.assertEqual(stages["398:368"],"sample2")

    def test_own_loras(self):
        rows=[{"file":"LTX 2.5/style.safetensors","strength":0.65,"on":True,"confirmed":True},
              {"file":"LTX 2.3/motion.safetensors","strength":1.15,"on":True,"confirmed":True},
              {"file":"LTX 2.5/off.safetensors","strength":0.5,"on":False,"confirmed":True}]
        for profile in ltx.PROFILES:
            for sage in ("0","1"):
                p=ltx.params(dict(profile=profile,own_loras=json.dumps(rows),sage=sage))
                names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
                g,stages=ltx.graph_for(TEMPLATE,p,names,"test")
                self.assertEqual(g["ltx_lora_0"]["inputs"],{"model":["398:384",0],"lora_name":rows[0]["file"],"strength_model":0.65})
                self.assertEqual(g["ltx_lora_1"]["inputs"]["model"],["ltx_lora_0",0])
                self.assertNotIn("ltx_lora_2",g)
                tail=["ltx_lora_1",0]
                if sage=="1":
                    self.assertEqual(g["ltx_sage"]["inputs"]["model"],tail)
                    tail=["ltx_sage",0]
                self.assertEqual(g["398:388"]["inputs"]["model"],tail)
                self.assertEqual(g["398:391"]["inputs"]["model"],tail)
        # Old project flags must not reactivate the retired DFR path.
        self.assertEqual(len(ltx.params({"dfr":"1","temporal":"1","own_loras":json.dumps(rows)})["own_loras"]),2)
        for bad in ("../secret.safetensors","LTX/IC-LoRA-depth.safetensors","Flux/style.safetensors"):
            with self.assertRaises(ValueError):ltx.parse_loras([dict(file=bad,on=True,strength=0.7,confirmed=True)])
        with self.assertRaises(ValueError):ltx.parse_loras([dict(file="x.safetensors",on=True,strength=.7,confirmed=False)])
        with self.assertRaises(ValueError):ltx.parse_loras(rows+[rows[0]])
        self.assertEqual(ltx.lora_kind("LTX 2.5/style.safetensors"),"ltx")
        self.assertEqual(ltx.lora_kind("LTX 2.5/ltx-2.5-22b-ic-lora-pixel-spatial-upscaler.safetensors"),"special")

    def test_sound_toggle_removes_audio_decode_and_track(self):
        for sound in ("1","0"):
            p=ltx.params({"sound":sound,"seed":"123"})
            names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
            g,stages=ltx.graph_for(TEMPLATE,p,names,"test")
            self.assertEqual("audio" in g["398:370"]["inputs"],sound=="1")
            self.assertEqual("398:358" in g,sound=="1")
            self.assertEqual("398:358" in stages,sound=="1")
            self.assertIn("398:366",g) # audio latent is part of joint LTX inference
            self.assertIn("ltx_audio",ltx.roles(p))

    def test_dimensions_and_validation(self):
        for aspect in ltx.ASPECTS:
            for mp in ltx.MP:
                p=ltx.params({"aspect":aspect,"megapixels":mp,"duration":5,"fps":25})
                self.assertEqual(p["width"]%64,0)
                self.assertEqual(p["height"]%64,0)
                self.assertEqual(p["frames"]%8,1)
        for form in ({"profile":"unknown"},{"vae":"wrong"},{"duration":"nan"},{"fps":"12"},{"seed":"-1"},{"seed":"9999999999999999999999"}):
            with self.assertRaises(ValueError): ltx.params(form)

    def test_first_last_official_graph_all_profiles(self):
        template=(Path(__file__).parents[1]/"graphsltx/first_last.json").read_text(encoding="utf8")
        for profile in ltx.PROFILES:
            for sound in ("0","1"):
                for enhance in ("0","1"):
                    for sage in ("0","1"):
                        p=ltx.params(dict(variant="flf",profile=profile,sound=sound,enhance=enhance,sage=sage,seed="456"))
                        names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
                        self.assertNotIn("ltx_spatial",names)
                        g,st=ltx.graph_first_last(template,p,names,"Motion between exact frames","start.png","end.png")
                        self.assertEqual(g["start_guide"]["inputs"]["frame_idx"],0)
                        self.assertEqual(g["end_guide"]["inputs"]["frame_idx"],-1)
                        self.assertEqual(g["start_guide"]["inputs"]["strength"],0.7)
                        self.assertEqual(g["end_guide"]["inputs"]["strength"],0.7)
                        self.assertEqual(g["first"]["inputs"]["image"],"start.png")
                        self.assertEqual(g["last"]["inputs"]["image"],"end.png")
                        self.assertEqual(g["video_latent"]["inputs"]["width"],p["width"])
                        self.assertEqual(g["video_latent"]["inputs"]["length"],p["frames"])
                        self.assertEqual(g["separate"]["inputs"]["av_latent"],["sample",1])
                        self.assertEqual(g["decode"]["inputs"]["samples"],["crop_guides",2])
                        self.assertEqual(sum(n["class_type"]=="SamplerCustomAdvanced" for n in g.values()),1)
                        self.assertEqual("audio" in g["video"]["inputs"],sound=="1")
                        self.assertEqual("enhance_prompt" in g,enhance=="1")
                        self.assertEqual("ltx_sage" in g,sage=="1")
                        self.assertEqual(g["398:384"]["class_type"],ltx.loader(ltx.PROFILES[profile][0])[0])
                        for node in g.values():
                            for value in node["inputs"].values():
                                if isinstance(value,list):self.assertIn(value[0],g)
        with self.assertRaises(ValueError):ltx.graph_first_last(template,p,names,"test","first.png",None)
        self.assertEqual(ltx.model_prompt("First frame @image1, move toward final frame @image2.",True,True),"First frame, move toward final frame.")
        self.assertEqual(ltx.model_prompt("Move from @image1 to @image2.",True,True),"Move from the provided first frame to the provided final frame.")

    def test_kitchen_attention_is_mutually_exclusive_and_uses_both_graphs(self):
        for variant in ("i2v","flf"):
            p=ltx.params({"variant":variant,"kitchen":"1","profile":"q4"})
            names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
            if variant=="flf":
                g,_=ltx.graph_first_last((Path(__file__).parents[1]/"graphsltx/first_last.json").read_text(encoding="utf8"),p,names,"test","a.png","b.png")
                self.assertEqual(g["guider"]["inputs"]["model"],["ltx_kitchen",0])
            else:
                g,_=ltx.graph_for(TEMPLATE,p,names,"test")
                self.assertEqual(g["398:388"]["inputs"]["model"],["ltx_kitchen",0])
                self.assertEqual(g["398:391"]["inputs"]["model"],["ltx_kitchen",0])
            self.assertEqual(g["ltx_kitchen"]["inputs"]["attention"],"comfy kitchen attention")
            self.assertNotIn("ltx_sage",g)
        with self.assertRaises(ValueError):ltx.params({"sage":"1","kitchen":"1"})

    def test_ingredients_graph_all_profiles(self):
        template=(Path(__file__).parents[1]/"graphsltx/ingredients.json").read_text(encoding="utf8")
        for profile in ltx.PROFILES:
            for attention in ("kitchen","sage","none"):
                for sound in ("0","1"):
                    p=ltx.params(dict(variant="ingredients",profile=profile,sound=sound,duration=5,seed="456",**({attention:"1"} if attention!="none" else {})))
                    names={r:catalog.model_entry(r,"default")["name"] for r in ltx.roles(p)}
                    self.assertIn("ltx_ingredients",names)
                    self.assertNotIn("ltx_spatial",names)
                    g,st=ltx.graph_ingredients(template,p,names,"Reference sheet: red bag.\nGenerated video: a person picks it up.","sheet.png")
                    self.assertEqual(g["ic_lora"]["inputs"]["lora_name"],names["ltx_ingredients"])
                    self.assertEqual(g["ingredient_guide"]["inputs"]["latent_downscale_factor"],["ic_lora",1])
                    self.assertEqual(g["repeat"]["inputs"]["amount"],p["frames"])
                    self.assertEqual(g["guider"]["inputs"]["model"],["ic_lora" if attention=="none" else "ltx_"+attention,0])
                    if attention!="none":self.assertEqual(g["ltx_"+attention]["inputs"]["model"],["ic_lora",0])
                    self.assertEqual(sum(n["class_type"]=="SamplerCustomAdvanced" for n in g.values()),1)
                    self.assertEqual(g["separate"]["inputs"]["av_latent"],["sample",0])
                    self.assertEqual("audio" in g["video"]["inputs"],sound=="1")
                    self.assertEqual(g["398:384"]["class_type"],ltx.loader(ltx.PROFILES[profile][0])[0])
                    for node in g.values():
                        for value in node["inputs"].values():
                            if isinstance(value,list):self.assertIn(value[0],g)
        with self.assertRaises(ValueError):ltx.params({"variant":"ingredients","duration":2})
        with self.assertRaises(ValueError):ltx.ingredients_prompt("no headings")
        self.assertIn("reference panel 1",ltx.ingredients_prompt("Reference sheet: @image1.\nGenerated video: the bag opens."))
        raw="Reference sheet: Panel 1 (left) @image1: bag. Panel 2 (right) @image2: table.\nGenerated video: the object from Panel 1 @image1 moves across @image2."
        cooked=ltx.ingredients_prompt(raw)
        self.assertIn("Panel 1 (left): bag",cooked)
        self.assertIn("Panel 1 moves across reference panel 2",cooked)
        self.assertNotIn("@image",cooked)
        self.assertEqual(ltx.ingredients_prompt(raw,keep_anchors=True),raw)


    def test_catalog_isolation(self):
        all_modes={x for roles in catalog.MODE_ROLES.values() for x in roles}
        self.assertTrue(all(r not in all_modes for r in ltx.roles(ltx.params({}))))
        self.assertTrue(catalog.looks_right("ltx_dit_q4","LTX 2.5\\ltx-2.5-22b-distilled-UD-Q4_K_XL.gguf"))
        self.assertFalse(catalog.looks_right("ltx_dit_q4","minimax.gguf"))
        self.assertFalse(any(level=="bad" for level,_ in catalog.compat_notes("ltx","ltx_dit_q4","ltx-2.5-22b-distilled-UD-Q4_K_XL.gguf")))

class RouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_multipart_fixed_seed_and_real_image(self):
        from unittest.mock import patch, AsyncMock
        from aiohttp import web
        class Field:
            def __init__(self,name,value,filename=None): self.name=name;self.value=value;self.filename=filename
            async def text(self): return self.value
        class Request:
            async def multipart(self):
                async def fields():
                    for k,v in {"profile":"q4","prompt":"test","seed":"123","enhance":"1","fps":"24","sound":"0","studio_project_id":"test123"}.items():yield Field(k,v)
                    yield Field("first","","image.png")
                return fields()
        class App:
            def rh(self):return False
            async def upload_input(self,field,rh):self.uploaded=field.filename;return "h3studio/test.png"
            def studio_project_folder(self,project):return "LTX_test"
            async def queue(self,graph,stages,meta):self.graph=graph;self.meta=meta;return web.json_response({"prompt_id":"test"})
        p=ltx.params({"profile":"q4","enhance":"1"})
        st={"ready":True,"files":[{"role":r,"selected":catalog.model_entry(r,"default")["name"]} for r in ltx.roles(p)]}
        app=App()
        with patch.object(ltx,"inspect",AsyncMock(return_value=st)):
            result=await ltx.generate(app,Request(),Path(__file__).parents[1],
                project_of=lambda f:{"id":f["studio_project_id"],"name":"Test","folder_title":"Test"},
                tag_outputs=lambda g,p,n:g["75"]["inputs"].update(filename_prefix="H3Workspace/Проекты/"+p["folder"]+"/"+n))
        self.assertEqual(result.status,200);self.assertEqual(app.uploaded,"image.png")
        self.assertEqual(app.graph["395"]["inputs"]["image"],"h3studio/test.png")
        self.assertEqual(app.meta["seed"],123)
        self.assertEqual(app.meta["mode"],"ltx")
        self.assertEqual(app.meta["studio_project"]["id"],"test123")
        self.assertEqual(app.meta["studio_project"]["workspace"],"ltx")
        self.assertEqual(app.meta["result_name"],ltx.video_title("test"))
        self.assertEqual(app.meta["studio_video_name"],app.meta["result_name"])
        self.assertTrue(app.graph["75"]["inputs"]["filename_prefix"].endswith(app.meta["result_name"]))
        self.assertFalse(app.meta["ltx"]["sound"])
        self.assertNotIn("audio",app.graph["398:370"]["inputs"])
        self.assertEqual(app.graph["398:380"]["inputs"]["sampling_mode.seed"],123)

    async def test_first_last_multipart_requires_both_and_routes_to_independent_graph(self):
        from unittest.mock import patch, AsyncMock
        from aiohttp import web
        class Field:
            def __init__(self,name,value,filename=None):self.name=name;self.value=value;self.filename=filename
            async def text(self):return self.value
        class Request:
            def __init__(self,both):self.both=both
            async def multipart(self):
                async def fields():
                    for k,v in {"variant":"flf","profile":"q4","prompt":"First frame @image1, move to final frame @image2.","sound":"0"}.items():yield Field(k,v)
                    yield Field("first","","start.png")
                    if self.both:yield Field("last","","end.png")
                return fields()
        class App:
            def rh(self):return False
            async def upload_input(self,field,rh):return field.filename
            async def queue(self,graph,stages,meta):
                self.graph=graph;self.meta=meta;return web.json_response({"prompt_id":"test"})
        p=ltx.params({"variant":"flf"})
        st={"ready":True,"files":[{"role":r,"selected":catalog.model_entry(r,"default")["name"]} for r in ltx.roles(p)]}
        app=App()
        with patch.object(ltx,"inspect",AsyncMock(return_value=st)):
            with self.assertRaises(web.HTTPBadRequest):
                await ltx.generate(app,Request(False),Path(__file__).parents[1])
            response=await ltx.generate(app,Request(True),Path(__file__).parents[1])
        self.assertEqual(response.status,200)
        self.assertEqual(app.graph["first"]["inputs"]["image"],"start.png")
        self.assertEqual(app.graph["last"]["inputs"]["image"],"end.png")
        self.assertEqual(app.meta["ltx"]["variant"],"flf")
        self.assertEqual(app.meta["prompt"],"First frame, move to final frame.")
        self.assertNotIn("audio",app.graph["video"]["inputs"])

    async def test_kitchen_missing_backend_blocks_only_when_selected(self):
        from unittest.mock import patch,AsyncMock
        class App:
            comfy="http://remote:8188"
            dl_task=None
            def rh(self):return False
            async def comfy_json(self,*a,**kw):return 200,[]
        app=App()
        p=ltx.params({"kitchen":"1","variant":"flf"})
        nodes=set(ltx.BASE_NODES)|set(ltx.IMAGE_NODES)|{"LTXVAddGuide","LTXVCropGuides","SamplerEulerAncestral",ltx.SAGE_NODE,ltx.KITCHEN_NODE}
        info={n:{"input":{"required":{}}} for n in nodes}
        for role in ltx.roles(p):
            cls,key=ltx.loader(role)
            info.setdefault(cls,{"input":{"required":{}}})["input"]["required"].setdefault(key,[[]])[0].append(catalog.model_entry(role,"default")["file"])
        info[ltx.KITCHEN_NODE]["input"]["required"]["attention"]=["COMBO",{"options":["pytorch attention"]}]
        with patch.object(ltx,"_infos",AsyncMock(return_value=info)):
            data=await ltx.inspect(app,p,True)
            self.assertFalse(data["ready"]);self.assertFalse(data["kitchen_available"])
            self.assertTrue(any("Kitchen" in n for n in data["missing_nodes"]))
            standard=await ltx.inspect(app,ltx.params({"variant":"flf"}),True)
            self.assertTrue(standard["ready"])
            info[ltx.KITCHEN_NODE]["input"]["required"]["attention"][1]["options"].append(ltx.KITCHEN_BACKEND)
            ready=await ltx.inspect(app,p,True)
            self.assertTrue(ready["ready"]);self.assertTrue(ready["kitchen_available"])

    async def test_ingredients_requires_correct_lora_and_routes_sheet(self):
        from unittest.mock import patch, AsyncMock
        from aiohttp import web
        class Field:
            def __init__(self,name,value,filename=None):self.name=name;self.value=value;self.filename=filename
            async def text(self):return self.value
        class Request:
            async def multipart(self):
                async def fields():
                    for k,v in {"variant":"ingredients","profile":"q4","prompt":"Reference sheet: Panel 1 @image1: bag.\nGenerated video: camera pans.","sound":"0","duration":"5"}.items():yield Field(k,v)
                    yield Field("first","","ingredients-reference-sheet.png")
                return fields()
        class App:
            comfy="http://remote:8188"
            dl_task=None
            def rh(self):return False
            async def comfy_json(self,*a,**kw):return 200,[]
            async def upload_input(self,field,rh):return field.filename
            async def queue(self,graph,stages,meta):self.graph=graph;self.meta=meta;return web.json_response({"prompt_id":"test"})
        app=App();p=ltx.params({"variant":"ingredients"})
        graph=json.loads((Path(__file__).parents[1]/"graphsltx/ingredients.json").read_text("utf8"))
        nodes={n["class_type"] for n in graph.values()}|{"UnetLoaderGGUF",ltx.SAGE_NODE,ltx.KITCHEN_NODE}
        info={n:{"input":{"required":{}}} for n in nodes}
        for role in ltx.roles(p):
            cls,key=ltx.loader(role);choices=info.setdefault(cls,{"input":{"required":{}}})["input"]["required"].setdefault(key,[[]])[0]
            if role!="ltx_ingredients":choices.append(catalog.model_entry(role,"default")["file"])
        with patch.object(ltx,"_infos",AsyncMock(return_value=info)):
            missing=await ltx.inspect(app,p,True)
            self.assertFalse(missing["ready"]);self.assertFalse(next(f for f in missing["files"] if f["role"]=="ltx_ingredients")["have"])
            with self.assertRaises(web.HTTPBadRequest):await ltx.generate(app,Request(),Path(__file__).parents[1])
            info["LTXICLoRALoaderModelOnly"]["input"]["required"]["lora_name"][0].append(catalog.model_entry("ltx_ingredients","default")["file"])
            self.assertTrue((await ltx.inspect(app,p,True))["ready"])
            resp=await ltx.generate(app,Request(),Path(__file__).parents[1])
            self.assertEqual(resp.status,200);self.assertEqual(app.graph["first"]["inputs"]["image"],"ingredients-reference-sheet.png");self.assertEqual(app.meta["ltx"]["variant"],"ingredients")

    async def test_cloud_refused(self):
        from aiohttp import web
        class App:
            def rh(self):return True
        with self.assertRaises(web.HTTPBadRequest):
            await ltx.generate(App(),None,Path(__file__).parents[1])

if __name__=="__main__": unittest.main()
