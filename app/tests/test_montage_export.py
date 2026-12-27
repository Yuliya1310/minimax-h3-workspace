"""Single-clip export through the bundled ffmpeg and the ComfyUI fallback graph."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).parents[1]
sys.path.insert(0, str(APP))
import mp4info
import vmix
import workflows


class MontageExportTests(unittest.TestCase):
    def test_single_clip_graph_uses_source_without_concat(self):
        graph, _ = workflows.montage_graph(['clip.mp4'], [(64, 48)])
        self.assertNotIn('C', graph)
        self.assertEqual(graph['S']['inputs']['video'], ['L0', 0])

    def test_single_trimmed_clip_keeps_soundtrack_and_trim(self):
        graph, _ = workflows.montage_graph(['clip.mp4'], [(64, 48)], cuts=[0.4],
                                          timing=[(1.0, 1.0)], starts=[0.2], mute=[True])
        self.assertNotIn('C', graph)
        self.assertEqual(graph['T0']['inputs']['start_time'], 0.2)
        self.assertEqual(graph['ONE']['inputs']['video'], ['T0', 0])
        self.assertEqual(graph['OUT']['inputs']['audio'], ['Q0', 0])

    def test_two_clips_still_concatenate(self):
        graph, _ = workflows.montage_graph(['one.mp4', 'two.mp4'], [(64, 48), (64, 48)])
        self.assertEqual(graph['C']['class_type'], 'ConcatenateVideo')

    def test_original_song_replaces_scene_audio_but_explicit_tracks_remain(self):
        # Synthetic diagnostic tones only, no user media. Distinct frequencies prove whether
        # embedded audio is leaking into the final export at either scene boundary.
        import array, math
        ff = str(APP / 'bin/ffmpeg.exe')
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            def run(*args):
                return subprocess.run([ff, '-v', 'error', '-nostdin', '-y', *map(str, args)],
                                      check=True, capture_output=True, creationflags=vmix.NOWIN)
            clips=[]
            for i,freq in enumerate((440,660)):
                source=folder/f'scene{i}.mp4'
                run('-f','lavfi','-i','color=c=blue:s=64x48:r=24:d=1',
                    '-f','lavfi','-i',f'sine=frequency={freq}:duration=1',
                    '-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac','-shortest',source)
                clips.append(dict(path=str(source),start=0,dur=1,has_audio=True,mute=False,look={}))
            song=folder/'original.wav'
            extra=folder/'extra.wav'
            run('-f','lavfi','-i','sine=frequency=880:duration=2','-c:a','pcm_s16le',song)
            run('-f','lavfi','-i','sine=frequency=1100:duration=2','-c:a','pcm_s16le',extra)
            tracks=[dict(path=str(song),at=0,a=0,dur=2,vol=0),dict(path=str(extra),at=0,a=0,dur=2,vol=-6)]
            def amp(xs,f):
                w=2*math.pi*f/48000
                return 2*math.hypot(sum(x*math.sin(i*w) for i,x in enumerate(xs)),
                                    sum(x*math.cos(i*w) for i,x in enumerate(xs)))/len(xs)
            for replace in (False,True):
                output=folder/f'mix-{replace}.mp4'
                with patch.object(vmix,'encoder',return_value='libx264'):
                    args=vmix.build_args(ff,folder,clips,(64,48),24,tracks,0,'normal',False,output,
                                         replace_clip_audio=replace)
                run(*args)
                raw=run('-i',output,'-vn','-ac','1','-ar','48000','-f','f32le','pipe:1').stdout
                samples=array.array('f');samples.frombytes(raw)
                for start,freq in ((0.25,440),(1.25,660)):
                    xs=samples[int(start*48000):int((start+0.5)*48000)]
                    self.assertGreater(amp(xs,880),0.03)
                    self.assertGreater(amp(xs,1100),0.01)
                    if replace:
                        self.assertLess(amp(xs,freq),0.002)
                    else:
                        self.assertGreater(amp(xs,freq),0.03)

    def test_real_join_of_enlarged_clips_keeps_enlarged_resolution(self):
        ff = str(APP / 'bin/ffmpeg.exe')
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            clips = []
            for k, colour in enumerate(('blue', 'red')):
                path = folder / f'upscaled-{k}.mp4'
                subprocess.run([ff, '-v', 'error', '-nostdin', '-y', '-f', 'lavfi',
                                '-i', f'color=c={colour}:s=128x96:r=24:d=1',
                                '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)],
                               check=True, capture_output=True, creationflags=vmix.NOWIN)
                clips.append(dict(path=str(path), start=0.1, dur=0.5,
                                  has_audio=False, mute=True, look={}))
            size = vmix.probe(ff, clips[0]['path'])
            self.assertEqual(size[:2], (128, 96))
            output = folder / 'joined.mp4'
            with patch.object(vmix, 'encoder', return_value='libx264'):
                args = vmix.build_args(ff, folder, clips, size[:2], size[2], [], 0,
                                      'high', True, output)
            subprocess.run([ff, *args], check=True, capture_output=True, creationflags=vmix.NOWIN)
            self.assertEqual(vmix.probe(ff, str(output))[:2], (128, 96))
            self.assertAlmostEqual(mp4info.track_seconds(output.read_bytes())['vide'], 1.0, delta=0.1)

    def test_real_single_clip_export_with_and_without_audio(self):
        ff = str(APP / 'bin/ffmpeg.exe')
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            source = folder / 'source.mp4'
            subprocess.run([ff, '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48:r=24:d=1',
                            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p',
                            '-c:a', 'aac', '-shortest', str(source)], check=True, capture_output=True, creationflags=vmix.NOWIN)
            clip = {'path': str(source), 'start': 0.2, 'dur': 0.4, 'has_audio': True, 'mute': False, 'look': {}}
            for silent in [False, True]:
                output = folder / f'export-{silent}.mp4'
                with patch.object(vmix, 'encoder', return_value='libx264'):
                    args = vmix.build_args(ff, folder, [clip], (64, 48), 24, [], 0, 'normal', silent, output)
                subprocess.run([ff, *args], check=True, capture_output=True, creationflags=vmix.NOWIN)
                timing = mp4info.track_seconds(output.read_bytes())
                self.assertAlmostEqual(timing['vide'], 0.4, delta=0.09)
                self.assertEqual('soun' in timing, not silent)
                self.assertEqual(vmix.probe(ff, str(output))[:2], (64, 48))


if __name__ == '__main__':
    unittest.main()
