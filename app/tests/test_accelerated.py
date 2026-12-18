"""Regression checks for the isolated pi-H3 workflow and dependency discovery."""
import asyncio
import copy
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import accelerated as ac
import catalog
import workflows as wf
from aiohttp import web


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.names = {k: k + '.safetensors' for k in ('base', 'adapter', 'text_encoder', 'video_vae', 'audio_vae', 'realism')}

    def test_modes_media_realism_and_graph_connections(self):
        for steps in (2, 4):
            for media in ((), ('first.png',), ('first.png', 'last.png')):
                for realism in (False, True):
                    g, stages, p = ac.graph(self.names, 'A person speaking', 864, 480, 5, 2**60+1,
                                           steps, *media, realism=realism, strength=.65)
                    for node in g.values():
                        for value in node['inputs'].values():
                            if isinstance(value, list):
                                self.assertIn(value[0], g)
                    self.assertTrue(set(stages) <= set(g))
                    self.assertEqual(g['10']['inputs']['sigmas'], ac.SIGMAS[steps])
                    self.assertEqual(len(ac.SIGMAS[steps].split(',')), steps + 1)
                    self.assertEqual(g['8']['inputs']['noise_seed'], 2**60+1)
                    self.assertEqual(g['2']['inputs']['strength_model'], 1)
                    self.assertEqual(stages['12'], 'sample')
                    self.assertEqual(g['7']['inputs']['length'], wf.frames(5))
                    self.assertEqual('first_frame' in g['7']['inputs'], bool(media))
                    self.assertEqual('last_frame' in g['7']['inputs'], len(media) == 2)
                    self.assertEqual('17' in g, realism)
                    self.assertEqual(p.startswith('r34l1sm'), realism)
                    self.assertNotIn('BlockSparseAttention', [n['class_type'] for n in g.values()])

    def test_experimental_duration_is_one_pass_with_exact_audio_video_trim(self):
        for reference in (False, True):
            for sampler in ('custom', 'standard'):
                for steps in (2, 4):
                    g, stages, _ = ac.graph(self.names, 'Test', 864, 480, 30, 42, steps,
                                              reference=reference, sampler=sampler)
                    self.assertEqual(g['7']['inputs']['length'], 736)
                    self.assertEqual(list(stages.values()).count('sample'), 1)
                    self.assertEqual(g['27']['inputs'], {'video': ['15', 0], 'start_time': 0.0,
                                                         'duration': 30.0, 'strict_duration': True})
                    self.assertEqual(g['16']['inputs']['video'], ['27', 0])
        normal, _, _ = ac.graph(self.names, 'Test', 864, 480, 15, 42)
        self.assertNotIn('27', normal)
        self.assertEqual(normal['16']['inputs']['video'], ['15', 0])

    def test_existing_video_graph_remains_unchanged(self):
        models = {k: k for k in ('fast_unet', 'text_encoder', 'video_vae', 'audio_vae')}
        before = wf.video_graph(models, 'Original', 864, 480, 5, 42)
        ac.graph(self.names, 'New', 864, 480, 5, 42, steps=2, realism=True)
        self.assertEqual(before, wf.video_graph(models, 'Original', 864, 480, 5, 42))
        self.assertEqual(models['fast_unet'], 'fast_unet')

    def test_invalid_recipe_is_rejected(self):
        for query in ({'steps': 3}, {'steps': 'bad'}, {'strength': 'nan'}, {'strength': 2}):
            with self.assertRaises(web.HTTPBadRequest):
                ac.selections(query)

    def test_sol_attention_reaches_sampler_with_original_sigmas(self):
        g, _, _ = ac.graph(self.names, 'Test', 1344, 768, 5, 42, steps=2,
                           sol={'tau': 1.3, 'start_percent': 0.0, 'end_percent': 1.0})
        self.assertEqual(g['18']['inputs']['model'], ['3', 0])
        self.assertEqual(g['11']['inputs']['model'], ['18', 0])
        self.assertEqual(g['10']['inputs']['sigmas'], ac.SIGMAS[2])

    def test_blogger_reference_recipe_and_sampler_switch(self):
        names = {**self.names, 'lms': 'lms', 'afterlight': 'afterlight'}
        for steps in (2, 4):
            for sampler in ('custom', 'standard'):
                g, stages, _ = ac.graph(names, 'Dialogue', 1344, 768, 10, 42, steps,
                    first='ref.png', reference=True, styles=True, sampler=sampler, blogger=True)
                self.assertEqual(g['7']['class_type'], 'MiniMaxH3ReferenceToVideo')
                self.assertEqual(g['7']['inputs']['ref_images.ref_image_0'], ['21', 0])
                self.assertEqual(g['2']['inputs']['model'], ['24', 0])
                self.assertEqual(g['2']['inputs']['strength_model'], .9 if steps == 2 else 1)
                self.assertEqual(g['3']['inputs']['model'], ['25', 0])
                self.assertEqual(g['25']['inputs']['strength_model'], .3)
                self.assertEqual(g['24']['inputs']['strength_model'], .35)
                self.assertNotIn('18', g)
                self.assertEqual(g['12']['class_type'], 'KSampler' if sampler == 'standard' else 'SamplerCustomAdvanced')
                if sampler == 'standard':
                    self.assertEqual(g['12']['inputs']['steps'], steps)
                    self.assertEqual(g['12']['inputs']['scheduler'], 'simple')
                    self.assertNotIn('10', g)
                else:
                    self.assertEqual(g['10']['inputs']['sigmas'], ac.SIGMAS[steps])
                for node in g.values():
                    for value in node['inputs'].values():
                        if isinstance(value, list): self.assertIn(value[0], g)

    def test_full_model_and_invalid_sampler_are_rejected(self):
        for form in ({'model': 'Minimax-h3_Singularity_ref2va_v1.3_int8.safetensors'}, {'sampler': 'bad'}):
            with self.assertRaises(web.HTTPBadRequest): ac.recipe(form)

    def test_reference_images_keep_order_and_limit(self):
        extra = [f'card-{i}.png' for i in range(2, 10)]
        g, _, _ = ac.graph(self.names, 'Two characters', 1344, 768, 10, 42,
                          first='first.png', reference=True, extra_refs=extra)
        inputs = g['7']['inputs']
        self.assertEqual(inputs['ref_images.ref_image_0'], ['21', 0])
        for index, filename in enumerate(extra, 1):
            node = inputs[f'ref_images.ref_image_{index}'][0]
            self.assertEqual(g[node]['inputs']['image'], filename)
        with self.assertRaises(ValueError):
            ac.graph(self.names, 'Too many', 1344, 768, 10, 42, first='first.png', reference=True, extra_refs=extra + ['extra.png'])


class DurationEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_30_seconds_is_queued_and_over_limit_is_rejected(self):
        fields = {'duration': '30', 'steps': '4', 'styles': '0'}
        state = SimpleNamespace(
            rh=lambda: False,
            read_form=AsyncMock(return_value=(fields, {}, 'Test', '16:9', '480p', 42)),
            comfy_json=AsyncMock(return_value=(200, {'Video Slice': {}})),
            with_post=AsyncMock(side_effect=lambda *a: a[-1]),   # own build: «Плавность» / «×2»
            queue=AsyncMock(return_value='queued'))
        report = {'ready': True, 'sol': None, 'names': {
            k: k + '.safetensors' for k in ('base', 'adapter', 'text_encoder', 'video_vae', 'audio_vae')}}
        with patch.object(ac, 'report_for', AsyncMock(return_value=report)):
            self.assertEqual(await ac.generate(state, None), 'queued')
        graph, _, meta = state.queue.call_args.args
        self.assertEqual(graph['7']['inputs']['length'], 736)
        self.assertEqual(meta['len'], 30)
        state.queue.reset_mock()
        for invalid in ('30.1', 'nan', 'inf', '2', 'oops'):
            fields['duration'] = invalid
            with self.assertRaises(web.HTTPBadRequest):
                await ac.generate(state, None)
        state.queue.assert_not_awaited()


class DependencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_file_download_does_not_fetch_other_missing_files(self):
        files = [{**ac.SING, 'role': 'base', 'have': False}, {**ac.ADAPTERS[2], 'role': 'adapter', 'have': False}]
        state = SimpleNamespace(rh=lambda: False, start_prepare=AsyncMock(return_value='queued'))
        request = SimpleNamespace(json=AsyncMock(return_value={'steps': 2, 'role': 'adapter'}))
        with patch.object(ac, 'report_for', AsyncMock(return_value={'files': files, 'missing_nodes': []})):
            self.assertEqual(await ac.prepare(state, request), 'queued')
        args = state.start_prepare.call_args.args
        self.assertEqual([f['role'] for f in args[2]], ['adapter'])

    async def test_adapter_choices_are_scoped_by_step_count(self):
        report = {'files': [{'role': 'adapter', 'have': True, 'required': True, 'options': ['four'], 'selected': 'four'}],
                  'names': {'adapter': 'four'}, 'missing_nodes': []}
        with patch.object(ac, 'inspect', AsyncMock(return_value=report)):
            r = await ac.report_for(None, {'steps': 4, 'picks': {'adapter2': 'two'}})
        self.assertTrue(r['ready'])
        self.assertEqual(r['names']['adapter'], 'four')

    def test_replacements_exclude_incompatible_families(self):
        self.assertEqual(ac.compatible('audio_vae', ['h3_video_vae.safetensors', 'h3_audio_vae.safetensors'], {}), ['h3_audio_vae.safetensors'])
        self.assertEqual(ac.compatible('adapter', [ac.ADAPTERS[4]['file'], ac.ADAPTERS[2]['file']], ac.ADAPTERS[2]), [ac.ADAPTERS[2]['file']])

    async def test_selected_adapter_and_existing_subfolders(self):
        class State:
            def choice(self): return catalog.DEFAULT_CHOICE
            async def comfy_json(self, method, path):
                cls = path.rsplit('/', 1)[-1]
                fields = {}
                for role, file in ac.resources(self, 2, True).items():
                    node, field = {'diffusion_models': ('UNETLoader', 'unet_name'), 'loras': ('LoraLoaderModelOnly', 'lora_name'),
                                   'text_encoders': ('CLIPLoader', 'clip_name'), 'vae': ('VAELoader', 'vae_name')}[file['category']]
                    if cls == node:
                        fields.setdefault(field, [[]])[0].append('AlreadyHere/' + file['file'])
                return 200, {cls: {'input': {'required': fields}}}
        state = State()
        report = await ac.inspect(state, 2, True)
        self.assertTrue(report['ready'])
        self.assertTrue(report['names']['adapter'].startswith('AlreadyHere/'))
        self.assertNotIn(ac.ADAPTERS[4]['file'], str(report['files']))
        four = await ac.inspect(state, 4, True)
        self.assertFalse(four['ready'])
        self.assertEqual([f['role'] for f in four['files'] if not f['have']], ['adapter'])


if __name__ == '__main__':
    unittest.main()
