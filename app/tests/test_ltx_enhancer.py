"""LTX-specific enhancer: actual local/API routing with fake completions, no paid calls."""
import json, sys, unittest
from pathlib import Path
from unittest.mock import patch
from functools import partial
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
sys.path.insert(0,str(Path(__file__).parents[1]))
import ltx, llmapi

class Stream:
    status=200
    @property
    def content(self):
        async def data():
            yield b'data: {"choices":[{"delta":{"content":"The camera moves forward."}}]}\n'
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n'
            yield b'data: [DONE]\n'
        return data()
    async def __aenter__(self):return self
    async def __aexit__(self,*_):pass

class FakeSession:
    def __init__(self):self.calls=[]
    def post(self,url,**kw):self.calls.append((url,kw));return Stream()

class Llm:
    url="http://127.0.0.1:7777"
    def installed(self,variant):return True
    def alive(self):return True
    def vision(self,variant):return True

class Dummy:
    def __init__(self):
        self.session=FakeSession();self.llm=Llm();self.jobs={}
        self.config=type("Config",(),{"data":{"llm_api":{"id":"p1","on":False},"llm_profiles":[{"id":"p1","name":"Example","model":"test-model","svc":"other","url":"https://example.invalid/v1","key":"NOT-REAL"}]}})()
    async def comfy_busy(self):return False
    async def llm_variant(self):return "fake"
class TestEnhancer(unittest.IsolatedAsyncioTestCase):
    def test_instruction_and_context(self):
        i2v=ltx.enhance_system(True,True,5,False)
        self.assertIn("first frame",i2v);self.assertIn("must be silent",i2v)
        self.assertIn("LTX-2.5",i2v);self.assertNotIn("<Picture",i2v)
        self.assertIn("Do not summarize or shorten",i2v);self.assertIn("depth of field",i2v);self.assertIn("explicit silence instruction",i2v);self.assertIn("minimal constructive edits",i2v)
        self.assertIn("Use present tense",i2v);self.assertIn("natural motion blur",i2v);self.assertIn("avoid redundant inventories",i2v);self.assertIn("Do not add a generic prohibition list",i2v)
        self.assertIn("Text-to-video",ltx.enhance_system(False,False,5,True))
        self.assertEqual(ltx.enhancement_request({"source":"local","prompt":"@image1\nBoat moves","first_frame":True})[1],"Boat moves")
        with self.assertRaises(ValueError):ltx.enhancement_request({"source":"api","prompt":"test","image":"data:image/png;base64,test"})
    def test_first_last_enhancer_requires_two_previews_when_vision_used(self):
        body={"source":"local","prompt":"First frame @image1, move to final frame @image2.",
              "first_frame":True,"last_frame":True,"image":"data:image/jpeg;base64,one","last_image":"data:image/jpeg;base64,two"}
        self.assertEqual(ltx.enhancement_request(body)[1],"First frame, move to final frame.")
        self.assertIn("fixed destination",ltx.enhance_system(True,True,5,True,True,True))
        with self.assertRaises(ValueError):ltx.enhancement_request({**body,"last_image":""})
        self.assertEqual(ltx.enhancement_request({**body,"image":"","last_image":""})[4],"")

    async def test_local_and_api_are_isolated(self):
        dummy=Dummy();app=web.Application();app.router.add_post("/enhance",partial(ltx.enhance,dummy))
        base={"prompt":"Boat moves forward","first_frame":False,"duration":5,"sound":False}
        async with TestClient(TestServer(app)) as client:
            local=await client.post("/enhance",json={**base,"source":"local"})
            self.assertEqual(local.status,200);self.assertIn("The camera moves forward",await local.text())
            url,kw=dummy.session.calls[0];self.assertTrue(url.startswith("http://127.0.0.1:7777"))
            self.assertNotIn("Authorization",kw["headers"]);self.assertIn("must be silent",kw["json"]["messages"][0]["content"])
            api={**base,"source":"api","api_profile":"p1","api_model":"test-model","api_service":"other","api_url":"https://example.invalid/v1"}
            refused=await client.post("/enhance",json=api);self.assertEqual(refused.status,400);self.assertEqual(len(dummy.session.calls),1)
            with patch.object(llmapi,"settings",return_value={"url":"https://example.invalid/v1","model":"test-model","key":"NOT-REAL"}):
                ok=await client.post("/enhance",json={**api,"confirmed_api":True});self.assertEqual(ok.status,200);self.assertIn("done",await ok.text())
            url,kw=dummy.session.calls[1];self.assertEqual(url,"https://example.invalid/v1/chat/completions");self.assertEqual(kw["json"]["model"],"test-model")
            self.assertFalse(dummy.config.data["llm_api"]["on"])
            self.assertFalse(kw["allow_redirects"])
            changed=await client.post("/enhance",json={**api,"confirmed_api":True,"api_model":"other"});self.assertEqual(changed.status,400);self.assertEqual(len(dummy.session.calls),2)
if __name__=="__main__":unittest.main()
