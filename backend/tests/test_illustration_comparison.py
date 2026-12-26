"""Standalone CPU-only tests; run via unittest, without the app pytest fixture."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zlib

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'compare_illustrations.py'
SCRATCH = Path.home() / 'AppData/Local/hermes/cache/scratch'


class ComparisonTests(unittest.TestCase):
    def test_offline_cli_is_deterministic_and_grouped(self):
        with tempfile.TemporaryDirectory(dir=SCRATCH) as tmp:
            tmp = Path(tmp)
            a, b = tmp / 'a', tmp / 'b'
            for dest in (a, b):
                # Run the actual entry point with CUDA/app/network blocked, not a
                # mocked planner. Blocking sockets does not constitute an OS sandbox.
                code = '''import runpy,sys

def guard(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.bind', 'subprocess.Popen'):
        raise AssertionError(event)
    if event == 'import' and args[0].partition('.')[0] in ('torch', 'app', 'sqlalchemy'):
        raise AssertionError(args[0])
sys.addaudithook(guard)
runpy.run_path(sys.argv.pop(1), run_name='__main__')
'''
                result = subprocess.run([sys.executable, '-E', '-c', code, str(SCRIPT), 'plan', '--out', str(dest),
                                         '--comfy', str(tmp / 'portable' / 'ComfyUI')],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((a / 'plan.json').read_bytes(), (b / 'plan.json').read_bytes())
            plan = json.loads((a / 'plan.json').read_bytes())
            self.assertEqual(len(plan['groups']), 9)
            for group in plan['groups']:
                q, k = group['renders']
                self.assertEqual({q['engine'], k['engine']}, {'installed-qwen', 'klein-4b-fp8'})
                for field in ('prompt', 'width', 'height', 'seed', 'refs'):
                    self.assertEqual(q[field], k[field])
                self.assertTrue(group['criteria'])
                self.assertNotIn(q['engine'], (a / 'review.html').read_text(encoding='utf-8'))
            self.assertEqual(len({g['id'] for g in plan['groups']}), 9)
            first, reroll, corrected, *_, before, fresh = plan['groups']
            for base, again, edit in zip(first['renders'], reroll['renders'], corrected['renders']):
                self.assertEqual(base['prompt'], again['prompt'])
                self.assertNotEqual(base['seed'], again['seed'])
                self.assertEqual(edit['refs'], [])
            for classic, novelty in zip(before['renders'], fresh['renders']):
                self.assertEqual((classic['engine'], classic['seed'], classic['refs']),
                                 (novelty['engine'], novelty['seed'], novelty['refs']))
                self.assertNotEqual(classic['prompt'], novelty['prompt'])

    @staticmethod
    def module():
        spec = importlib.util.spec_from_file_location('compare_illustrations', SCRIPT)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_chunk_fails_closed_then_preserves_only_owned_results(self):
        module = self.module()
        with tempfile.TemporaryDirectory(dir=SCRATCH) as tmp:
            path = Path(tmp)
            plan = module.make_plan(43127, 'smoke')
            calls = []
            def submit(graph, deadline):
                calls.append(graph)
                raise TimeoutError('delivery unknown')
            with self.assertRaises(PermissionError):
                module.run_chunk(plan, path, ['references/mara', 'references/tobin'], submit, admit=None)
            self.assertEqual(calls, [])
            with self.assertRaises(TimeoutError):
                module.run_chunk(plan, path, ['references/mara', 'references/tobin'], submit, admit=lambda _: None)
            self.assertEqual(len(calls), 1)
            event = json.loads((path / 'results.json').read_bytes())['references/mara']
            self.assertEqual(event['status'], 'unknown')
            self.assertEqual(event['graph_sha256'], hashlib.sha256(module.json_bytes(calls[0])).hexdigest())
            with self.assertRaisesRegex(ValueError, 'already attempted'):
                module.run_chunk(plan, path, ['references/mara'], submit, admit=lambda _: None)
            self.assertEqual(len(calls), 1)

    def test_flux3_first_pair_is_identical_in_prompt_dimensions_and_seed(self):
        module = self.module()
        plan = module.make_plan(43127, 'smoke', module.FLUX3, first_pair=True)
        pair = module.renders(plan)
        self.assertEqual(len(pair), 2)
        self.assertFalse(plan['references'])
        qwen, flux = sorted(pair, key=lambda row: row['engine'] != module.QWEN)
        for key in ('prompt', 'width', 'height', 'seed', 'refs'):
            self.assertEqual(qwen[key], flux[key])
        self.assertEqual((qwen['steps'], flux['steps'], flux['sampler']), (6, 4, 'er_sde'))
        graph = module.build_graph(flux)
        self.assertFalse(any(node['class_type'] in ('TextGenerate', 'LoadImage') for node in graph.values()))
        self.assertEqual(graph['2']['inputs']['type'], 'flux3')
        self.assertEqual(graph['2']['inputs']['device'], 'cpu')
        edit_row = next(row for row in module.renders(module.make_plan(43127, 'review', module.FLUX3))
                        if row['engine'] == module.FLUX3 and len(row['refs']) == 2)
        nodes = {node['class_type']: node['inputs'] for node in module.build_graph(edit_row).values()}
        conditioning = nodes['ReferenceMultiLatent']
        self.assertTrue(all(key in conditioning for key in ('images.image0', 'images.image1', 'positive', 'negative')))
        self.assertIn('<ref_image_0> is Mara, <ref_image_1> is Tobin', nodes['CLIPTextEncode']['text'])
        self.assertEqual(nodes['KSampler']['sampler_name'], 'euler')

    def test_two_reference_graphs_and_validated_fake_transport(self):
        module = self.module()
        with tempfile.TemporaryDirectory(dir=SCRATCH) as tmp:
            path = Path(tmp)
            plan = module.make_plan(43127, 'smoke')

            def png(w, h):
                def chunk(kind, data):
                    return len(data).to_bytes(4, 'big') + kind + data + zlib.crc32(kind + data).to_bytes(4, 'big')
                header = w.to_bytes(4, 'big') + h.to_bytes(4, 'big') + bytes([8, 2, 0, 0, 0])
                return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) +
                        chunk(b'IDAT', zlib.compress((b'\0' + b'\xff\x00\x00' * w) * h)) + chunk(b'IEND', b''))

            module.run_chunk(plan, path, ['references/mara', 'references/tobin'], lambda *_: png(384, 384), admit=lambda _: None)
            pair = plan['groups'][3]['renders']
            for row in pair:
                graph = module.build_graph(row)
                self.assertEqual([n['inputs']['image'] for n in graph.values() if n['class_type'] == 'LoadImage'],
                                 ['nexus-compare-mara.png', 'nexus-compare-tobin.png'])
                module.run_chunk(plan, path, [row['id']], lambda *_: png(512, 384), admit=lambda _: None)
            results = json.loads((path / 'results.json').read_bytes())
            for row in pair:
                entry = results[row['id']]
                self.assertEqual(entry['status'], 'done')
                self.assertEqual(entry['png_sha256'], hashlib.sha256(module.png_path(path, row['id']).read_bytes()).hexdigest())
                self.assertEqual(set(entry['refs']), {'nexus-compare-mara.png', 'nexus-compare-tobin.png'})


if __name__ == '__main__':
    unittest.main()
