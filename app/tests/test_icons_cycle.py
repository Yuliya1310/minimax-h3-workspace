"""Regression: non-loop icon generation must not be conditioned on the last frame."""
import json,sys,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import workflows,agent
BASE=json.loads((Path(__file__).resolve().parents[1]/"icon_nodes/icons_workflow_api.json").read_text(encoding="utf-8"))
class IconCycleTests(unittest.TestCase):
    def test_graph(self):
        for background in (False,True):
            for loop in (False,True):
                for method in ("green","rmbg","matanyone"):
                    o={"mode":"image","image":"test.png","prompt":"A character raises its arm.","seconds":8,"seed":42,"folder":"test","method":method,"loop":loop,"with_background":background,"png":True,"webp":True,"telegram":False}
                    g,st,need=workflows.icons_api_graph(BASE,o)
                    inputs=g["105:104"]["inputs"]
                    self.assertEqual(inputs["first_frame"],["163",0])
                    self.assertEqual("last_frame" in inputs,loop)
                    self.assertEqual(inputs["prompt"],o["prompt"])
                    self.assertEqual(g["105:111"]["inputs"]["value"],8.0)
                    if not background:
                        self.assertEqual(g["240"]["inputs"]["find_loop"],loop)
                        self.assertEqual(g["241"]["inputs"]["find_loop"],loop)
        self.assertIn("last_frame",BASE["105:104"]["inputs"])
    def test_telegram_unchanged(self):
        o={"mode":"image","image":"test.png","prompt":"test","seconds":3,"seed":1,"folder":"test","loop":False,"telegram":True}
        g,_,_=workflows.icons_api_graph(BASE,o)
        self.assertEqual(g["105:104"]["inputs"]["last_frame"],["163",0])
    def test_agent(self):
        off=agent.system_prompt("", "icon", {"duration":8,"icon_loop":False,"images":1})
        self.assertIn("зацикливание ВЫКЛЮЧЕНО",off)
        self.assertNotIn("returns to the exact pose",off)
        on=agent.system_prompt("", "icon", {"duration":8,"icon_loop":True,"images":1})
        self.assertIn("returns to the exact pose",on)
        self.assertNotIn("зацикливание ВЫКЛЮЧЕНО",on)
if __name__=="__main__":unittest.main()
