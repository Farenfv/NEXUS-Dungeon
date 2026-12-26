from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import windows_provision as wp  # noqa: E402

ORION = ('hf.co', 'bartowski', 'TheDrummer_Orion-26B-A4B-v1.1-GGUF', 'IQ4_XS')
MERO = ('hf.co', 'llmfan46', 'G4-MeroMero-26B-A4B-it-uncensored-heretic-GGUF', 'Q4_K_M')


def manifest(store: Path, *parts):
    path = store.joinpath('manifests', *parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{}')


class ModelStoreChoice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.home = root / 'UserData', root / 'home'
        self.system = self.home / '.ollama' / 'models'
        self.env = {'USERPROFILE': str(self.home)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_v110_layout_prefers_normal_store_that_has_meromero(self):
        # Reported bug: an older managed store held only Orion, so NEXUS hid MeroMero.
        manifest(self.data / 'model-store', *ORION)
        manifest(self.system, *ORION)
        manifest(self.system, *MERO)
        self.assertEqual(wp.default_model_dir(self.data, self.env), self.system)
        self.assertIn('hf.co/llmfan46/G4-MeroMero-26B-A4B-it-uncensored-heretic-GGUF:Q4_K_M', wp.store_models(self.system))

    def test_legacy_store_kept_when_it_alone_has_the_models(self):
        manifest(self.data / 'model-store', *ORION)
        self.assertEqual(wp.default_model_dir(self.data, self.env), self.data / 'model-store')

    def test_user_choice_and_ollama_models_env_win(self):
        manifest(self.data / 'model-store', *ORION)
        custom = Path(self.tmp.name) / 'D' / 'models'
        manifest(custom, *MERO)
        self.assertEqual(wp.default_model_dir(self.data, {**self.env, 'OLLAMA_MODELS': str(custom)}), custom)
        wp.save_model_dir(self.data, custom)
        self.assertEqual(wp.default_model_dir(self.data, self.env), custom)

    def test_library_names_are_reported_like_ollama(self):
        manifest(self.system, 'registry.ollama.ai', 'library', 'qwen3', '8b')
        self.assertEqual(wp.store_models(self.system), {'qwen3:8b'})

    @unittest.skipUnless(sys.platform == 'win32', 'Windows environment registry')
    def test_custom_drive_detected_from_windows_user_environment(self):
        import winreg
        drive = Path('D:/Ollama/models')
        # No write to HKCU or to the user's model store. An old shortcut's
        # process lacks OLLAMA_MODELS; query the real registry API boundary.
        with (patch.dict('os.environ', {}, clear=True),
              patch.object(winreg, 'OpenKey') as open_key,
              patch.object(winreg, 'QueryValueEx', return_value=(str(drive), winreg.REG_SZ)) as query,
              patch.object(wp, 'store_models', side_effect=AssertionError('Do not scan home/legacy when configured'))):
            self.assertEqual(wp.default_model_dir(self.data), drive)
        open_key.assert_called_once_with(winreg.HKEY_CURRENT_USER, 'Environment')
        self.assertEqual(query.call_args.args[1], 'OLLAMA_MODELS')

    def test_explicit_store_wins_over_legacy_even_without_manifests(self):
        legacy = self.data / 'model-store'
        manifest(legacy, *ORION)
        custom = Path(self.tmp.name) / 'custom' / 'models'
        self.assertEqual(wp.default_model_dir(self.data, {**self.env, 'OLLAMA_MODELS': str(custom)}), custom)
        self.assertFalse(custom.exists())


if __name__ == '__main__':
    unittest.main()
