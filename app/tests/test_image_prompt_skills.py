"""Actual Workspace skill registry and image prompt composition."""
import sys,tempfile,unittest
from pathlib import Path
from aiohttp import web
sys.path.insert(0,str(Path(__file__).parents[1]))
import agent
import v2p

class PromptSkills(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        user=Path(self.temp.name)
        custom=user/'designer-test'
        custom.mkdir()
        (custom/'SKILL.md').write_text('---\nname: My Designer\n---\nCUSTOM RULE: use exact format ABC.',encoding='utf8')
        (custom/'references').mkdir()
        (custom/'references'/'detail.md').write_text('EXTRA RULE FOR THIS MODEL.',encoding='utf8')
        self.registry=agent.Skills(Path(__file__).parents[1]/'skills',user,{})
    def tearDown(self): self.temp.cleanup()
    def test_catalog_and_exact_selected_rules(self):
        all_skills=v2p.image_skill_catalog(self.registry)
        by={s['id']:s for s in all_skills}
        for sid in ('hailuo-h3','ltx-2-5-director','krea-2','qwen-image-2-1-director-prompt','ideogram-4-6','flux2-klein','moss-image','minimax-h3-image','designer-test'):
            self.assertIn(sid,by)
        self.assertEqual(by['ltx-2-5-director']['kind'],'video')
        system,prompt,tokens=v2p.image_prompt_request(self.registry,{'skill':'designer-test','notes':'Камера едет вправо'})
        self.assertIn('CUSTOM RULE: use exact format ABC.',system)
        self.assertIn('EXTRA RULE FOR THIS MODEL.',system)
        self.assertNotIn('LTX 2.5 — готовый',system)
        self.assertIn('Камера едет вправо',prompt)
        self.assertEqual(tokens,4096)
        system,prompt,tokens=v2p.image_prompt_request(self.registry,{'skill':'ltx-2-5-director','notes':'7 seconds, camera slowly pans left.'},compact=True)
        self.assertIn('LTX 2.5 — готовый',system)
        self.assertIn('planned action',system)
        self.assertIn('7 seconds, camera slowly pans left.',prompt)
        self.assertEqual(tokens,2400)
    def test_universal_and_compact_skill(self):
        system,prompt,tokens=v2p.image_prompt_request(self.registry,{'language':'ru','length':'short'})
        self.assertEqual(system,v2p.IMAGE_SYSTEM)
        self.assertIn('Russian',prompt)
        self.assertEqual(tokens,350)
        system,prompt,_=v2p.image_prompt_request(self.registry,{'language':'en','notes':'change to soft light'})
        self.assertIn('change to soft light',prompt)
        chosen=next(x for x in self.registry.list() if x['id']=='hailuo-h3')
        system,prompt,_=v2p.image_prompt_request(self.registry,{'skill':'hailuo-h3'},compact=True)
        self.assertIn(self.registry.text(chosen,short=True),system)
        self.assertIn('video generation prompt',prompt)
        system,prompt,_=v2p.image_prompt_request(self.registry,{'skill':'krea-2'})
        self.assertIn('image generation prompt',prompt)
        self.assertNotIn('Write the prompt in English',prompt)
    def test_missing_or_oversized_rejected(self):
        for d in ({'skill':'does-not-exist'},{'notes':'x'*4001},{'skill':['not-a-string']}):
            with self.assertRaises(web.HTTPBadRequest):v2p.image_prompt_request(self.registry,d)
if __name__=='__main__':unittest.main()
