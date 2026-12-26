"""Offline launcher tests; direct unittest avoids application/conftest imports."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('launcher_warm', ROOT / 'scripts/launch_nexus.py')
assert spec is not None and spec.loader is not None
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
MODEL = 'nexus-orion-story:latest'


class WarmTests(unittest.TestCase):
    def test_reused_services_still_load_exact_model_at_saved_context(self):
        report = {'ready': True, 'checks': [], 'commands': launch.service_commands(),
                  'services': {'backend': 'owned-healthy', 'ui': 'owned-healthy', 'ollama': 'reachable'}}
        loaded = {'models': [{'name': MODEL, 'context_length': 262144}]}
        def health(name, endpoint=None, **kwargs):
            if endpoint == '/api/tags': return {'models': [{'name': MODEL}]}
            if endpoint == '/api/adventures': return [{'context_tokens': 262144}]
            if endpoint == '/api/ps':
                return loaded if post.called else {'models': [{'name': MODEL, 'context_length': 8192}]}
            return {'status': 'ok'}
        with patch.object(launch, 'preflight', return_value=report), \
             patch.object(launch, 'listener_snapshot', return_value=[]), \
             patch.object(launch, 'classify_service', return_value='owned-healthy'), \
             patch.object(launch, 'read_health', side_effect=health), \
             patch.object(launch, 'post_ollama', create=True, return_value={'done': True}) as post, \
             patch.object(launch, '_spawn', side_effect=AssertionError('must reuse')):
            self.assertEqual(launch.main(['--no-browser']), 0)
            post.assert_called_once_with({'model': MODEL, 'prompt': '', 'stream': False,
                                         'keep_alive': -1, 'options': {'num_ctx': 262144}}, ports=launch.PORTS)


    def test_default_launch_starts_missing_ollama(self):
        report = {'ready': True, 'checks': [], 'commands': launch.service_commands(),
                  'services': {'backend': 'owned-healthy', 'ui': 'owned-healthy', 'ollama': 'not-running'}}
        from unittest.mock import Mock
        child = Mock(pid=123)
        child.poll.return_value = None
        counts = {'ollama': 0}
        def classify(name, *a):
            if name == 'ollama':
                counts[name] += 1
                return 'missing' if counts[name] == 1 else 'owned-healthy'
            return 'owned-healthy'
        with patch.object(launch, 'preflight', return_value=report), \
             patch.object(launch, 'listener_snapshot', return_value=[]), \
             patch.object(launch, 'classify_service', side_effect=classify), \
             patch.object(launch, 'read_health', return_value={'version': 'test'}), \
             patch.object(launch, 'warm_story_model'), \
             patch.object(launch, 'stop_children'), \
             patch.object(Path, 'exists', return_value=True), \
             patch.object(launch, '_spawn', return_value=child) as spawn:
            self.assertEqual(launch.main(['--no-browser', '--stop-file', 'unused']), 0)
            spawn.assert_called_once()
            self.assertEqual(spawn.call_args.args[0], report['commands']['ollama'])


    def test_explicit_optouts_disable_start_and_warm(self):
        args = launch.build_parser().parse_args(['--no-start-ollama', '--no-warm-model'])
        self.assertIs(args.start_ollama, False)
        self.assertTrue(args.no_warm_model)

    def test_correct_resident_context_skips_reload(self):
        def health(name, endpoint=None, **kwargs):
            return {'/api/tags': {'models': [{'name': MODEL}]},
                    '/api/adventures': [{'context_tokens': 122880}],
                    '/api/ps': {'models': [{'name': MODEL, 'context_length': 122880}]}}[endpoint]
        with patch.object(launch, 'read_health', side_effect=health), \
             patch.object(launch, 'post_ollama') as post:
            launch.warm_story_model()
            post.assert_not_called()

    def test_missing_exact_installed_model_never_loads(self):
        with patch.object(launch, 'read_health', return_value={'models': [{'name': 'other:latest'}]}), \
             patch.object(launch, 'post_ollama') as post:
            with self.assertRaisesRegex(RuntimeError, 'not verified installed'):
                launch.warm_story_model()
            post.assert_not_called()

    def test_readback_wrong_context_fails(self):
        def health(name, endpoint=None, **kwargs):
            return {'/api/tags': {'models': [{'name': MODEL}]},
                    '/api/adventures': [{'context_tokens': 122880}],
                    '/api/ps': {'models': [{'name': MODEL, 'context_length': 8192}]}}[endpoint]
        with patch.object(launch, 'read_health', side_effect=health), \
             patch.object(launch, 'post_ollama', return_value={'done': True}):
            with self.assertRaisesRegex(RuntimeError, 'did not verify'):
                launch.warm_story_model()

    def test_missing_saved_metadata_discloses_default(self):
        import contextlib
        import io
        def health(name, endpoint=None, **kwargs):
            return {'/api/tags': {'models': [{'name': MODEL}]},
                    '/api/adventures': None, '/api/ps': {'models': []}}[endpoint]
        out = io.StringIO()
        with patch.object(launch, 'read_health', side_effect=health), \
             patch.object(launch, 'post_ollama', side_effect=OSError('offline')) as post, \
             contextlib.redirect_stdout(out):
            with self.assertRaises(OSError):
                launch.warm_story_model()
            self.assertEqual(post.call_args.args[0]['options']['num_ctx'], 122880)
        self.assertIn('metadata unavailable', out.getvalue())


    def test_no_ollama_check_excludes_ollama_from_listener_inspection(self):
        report = {'ready': True, 'checks': [], 'commands': launch.service_commands(), 'services': {}}
        with patch.object(launch, 'preflight', return_value=report), \
             patch.object(launch, 'listener_snapshot', return_value=[]) as snapshot, \
             patch.object(launch, 'classify_service', return_value='owned-healthy'), \
             patch.object(launch, 'read_health', return_value={'status': 'ok'}), \
             patch.object(launch, 'warm_story_model') as warm, \
             patch.object(launch, '_spawn', side_effect=AssertionError('no startup')):
            self.assertEqual(launch.main(['--no-browser', '--no-ollama-check']), 0)
            warm.assert_not_called()
            for call in snapshot.call_args_list:
                self.assertNotIn('ollama', call.args[0])

    def test_nonproduction_modes_never_start_or_warm_ollama(self):
        modes = [['--check'], ['--dry-run'], ['--offline'], ['--no-warm-model'],
                 ['--data-dir', 'unused', '--api-port', '8437', '--ui-port', '5187', '--fake-model']]
        for mode in modes:
            with self.subTest(mode=mode):
                report = {'ready': True, 'checks': [], 'commands': launch.service_commands(),
                          'services': {'ollama': 'not-running'}}
                with patch.object(launch, 'preflight', return_value=report), \
                     patch.object(launch, 'listener_snapshot', return_value=[]), \
                     patch.object(launch, 'classify_service', return_value='owned-healthy'), \
                     patch.object(launch, 'read_health', return_value={'status': 'ok'}), \
                     patch.object(Path, 'mkdir'), \
                     patch.object(launch, 'warm_story_model') as warm, \
                     patch.object(launch, '_spawn', side_effect=AssertionError('no startup')):
                    self.assertEqual(launch.main(['--no-browser', *mode]), 0)
                    warm.assert_not_called()


    def test_post_uses_bounded_empty_generate_transport(self):
        import json
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"done":true}'
        opener = MagicMock()
        opener.open.return_value = response
        payload = {'model': MODEL, 'prompt': '', 'keep_alive': -1, 'stream': False,
                   'options': {'num_ctx': 122880}}
        with patch.object(launch.urllib.request, 'build_opener', return_value=opener) as build:
            self.assertEqual(launch.post_ollama(payload), {'done': True})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, 'http://127.0.0.1:11434/api/generate')
        self.assertEqual(request.method, 'POST')
        self.assertEqual(json.loads(request.data), payload)
        self.assertEqual(opener.open.call_args.kwargs['timeout'], 300)
        self.assertEqual(build.call_args.args[0].proxies, {})
        self.assertIsNone(build.call_args.args[1].redirect_request(None, None, None, None, None, None))


if __name__ == '__main__':
    unittest.main(verbosity=2)
