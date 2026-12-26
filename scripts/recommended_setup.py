"""Review and run the Windows launcher bundle using the existing installers.

Review is passive. Only a confirmed, unchanged plan may start work. 'Verified'
means the stated file checks, not successful inference on the selected GPU.
"""
from dataclasses import asdict, dataclass, replace
import hashlib
from importlib.util import find_spec
import json
import os
from pathlib import Path
import re
import shutil
import stat
from threading import Lock
from urllib.request import Request, urlopen


GIB = 1 << 30
RESERVE = 512 << 20
OPTIONAL = {'semantic', 'voice', 'images'}
TITLES = {'runtime': 'Ollama', 'narrator': 'Story narrator', 'semantic': 'Semantic memory',
          'voice': 'Offline voice', 'images': 'ComfyUI + illustration models'}
# Qwen weights: official Ollama registry /v2/library/qwen2.5/manifests/<tag>.
# Gemma weights: exact upstream LFS pins in hardware-narrator-research.md.
_QWEN = {
    '0.5b': (397807936, 'c5396e06af294bd101b30dce59131a76d2b773e76950acc870eda801d3ab0515'),
    '1.5b': (986048512, '183715c435899236895da3869489cc30ac241476b4971a20285b1a462818a5b4'),
    '3b': (1929903008, '5ee4f07cdb9beadbbb293e85803c569b01bd37ed059d2715faa7bb405f31caa6'),
    '7b': (4683073952, '2bada8a7450677000f678be90653b85d364de7db25eb5ea54136ada5f3933730'),
}
_MERO = (17331776896, '9101d86b7f2aecd90ff0fb5f43ae73b2cbe580d335011fd60399aa864a3fe7e1')
_ORION = (14278610784, 'e9c430af9d842f1411efedaab7959d7686b41370bb4a8afbbac2f38d8c46166b')


class SetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class Step:
    key: str
    mode: str
    note: str
    path: str = ''
    download_bytes: int = 0
    disk_bytes: int = 0
    model: str = ''
    context_tokens: int | None = None
    default_selected: bool = True
    retained_bytes: int = 0
    choices: tuple = ()

    def display(self):
        return dict(asdict(self), title=TITLES[self.key], optional=self.key in OPTIONAL)


@dataclass(frozen=True)
class Plan:
    profile: str
    profile_label: str
    gpu: str | None
    detected_gpu: str | None
    rows: tuple[Step, ...]

    def review(self):
        value = {'profile': self.profile, 'profile_label': self.profile_label, 'gpu': self.gpu, 'detected_gpu': self.detected_gpu,
                 'rows': [row.display() for row in self.rows]}
        digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        return dict(value, review=digest)


def _pins(wp):
    from app.defaults import ORION_ALIAS

    return {**{f'qwen2.5:{size}-instruct-q4_K_M': pin for size, pin in _QWEN.items()},
            wp.RPBIZKIT: (16796018816, '5397b3ef6ebdddabc5140d78091806689caf19d798643486dfd54708e374b6dd'),
            wp.KERBEROS: (17211255584, '62fde0086e3c36c907b4b4d6c2827222769979a0b8252142cc85060fc3a04791'),
            wp.EPIGON: (7381395296, '74ac5e7604ceed26bfc2e624bc76a28575242a17f30b8af5ad96ee89d369d478'),
            wp.QWEN_HERETIC: (2497279424, 'd4d7fcd11d36495fa340f91b514ae3a47f5da21cf27c158d620d736e3bb35a61'),
            'qwen3.5:4b': (2648593216, 'a9d0a3e1d8c91732a3812becd31f8d4a8ff57414903f226306069f0437e2ac50'),
            'qwen3.5:9b': (5629109120, '02d45dc1cf451ba2475ac33b301c2dd8f985abe4c182ce04a1f2f5bf0260278d'),
            wp.MEROMERO['model']: _MERO, wp.ORION['model']: _ORION, ORION_ALIAS: _ORION}


def _manifest_path(store, model):
    name, tag = model.rsplit(':', 1)
    return store / 'manifests' / (name if '/' in name else 'registry.ollama.ai/library/' + name) / tag


def _dir(nx, path):
    info = nx.local_path_info(path)
    if info is not None and not stat.S_ISDIR(info.st_mode):
        raise SetupError(f'Expected a local folder: {path}. Nothing was replaced.')
    return info is not None


def _file(nx, path):
    info = nx.local_path_info(path)
    if info is not None and not stat.S_ISREG(info.st_mode):
        raise SetupError(f'Expected a regular local file: {path}. Nothing was replaced.')
    return info


def _runtime_plan(c, hw, config, port):
    if port:
        return Step('runtime', 'existing', 'Reuse the responding Ollama service; its binary is not verified by NEXUS.',
                    f'http://{c.nx.LOOP}:{port}')
    if config.get('ollama_address'):
        return Step('runtime', 'manual', 'The saved Ollama server did not respond. Restart it or choose a different source in Models.')
    wp, arch = c.provision, hw.get('arch')
    release = wp._manifest()['ollama']
    asset = release['windows'].get(arch)
    if not asset or not hw.get('windows') or (hw.get('windows_build') or 0) < 19045:
        return Step('runtime', 'manual', 'Pinned managed Ollama needs a supported x64 or ARM64 Windows installation.')
    mode = wp.managed_backend(hw)
    path = c.data / 'providers/ollama' / f'{release["tag"]}-{arch}-{mode}'
    if _dir(c.nx, path):
        return Step('runtime', 'verify', 'Verify the installed runtime against the pinned release receipt. No download on failure.', str(path))
    retained = wp._payload_bytes(asset, mode)
    disk = asset['bytes'] + retained
    free = hw.get('disk_free_bytes')
    if free is None or free < disk:
        return Step('runtime', 'manual', f'Allow about {disk / GIB:.1f} GiB of free space for the Ollama archive and extracted files.', str(path))
    backend = {'cpu': 'CPU', 'nvidia': 'NVIDIA CUDA candidate', 'vulkan': 'AMD Vulkan candidate'}[mode]
    return Step('runtime', 'install', f'Install the pinned managed Ollama {release["tag"]} ZIP ({backend}).', str(path),
                asset['bytes'], disk, retained_bytes=retained)


def _narrator_plan(c, hw, profile, config, saved, runtime, port, rows, starter_model):
    if port and not getattr(c.services, 'ollama_store', None):
        if rows is not None and c.nx.local_models({'models': rows}):
            return Step('narrator', 'existing', 'Keep the local models listed by external Ollama. Its files are not verified and nothing is pulled.', runtime.path)
        return Step('narrator', 'manual', 'External Ollama keeps its own library. Open Models to inspect or install a narrator there.')
    if runtime.mode == 'manual':
        return Step('narrator', 'manual', 'Set up Ollama first, then choose a narrator in Models.')
    wp = c.provision
    store = Path(getattr(c.services, 'ollama_store', None) or wp.default_model_dir(c.data))
    manifests = store / 'manifests'
    _dir(c.nx, store)
    have_manifests = _dir(c.nx, manifests) and next(manifests.iterdir(), None) is not None
    same_volume = store.anchor.casefold() == c.data.anchor.casefold()
    if same_volume:
        free = hw.get('disk_free_bytes')
        free = None if free is None else max(0, free - runtime.retained_bytes)
    else:
        free = shutil.disk_usage(wp._existing_ancestor(store)).free
    # First-run verification only accepts models with bundled weight hashes.
    choices = wp.story_choices(dict(hw, model_disk_free_bytes=free), {'hardware_profile': profile})
    preferred = next((item for item in choices if item['label'] == c.starter_label), choices[0] if choices else None)
    pins = _pins(wp)
    if starter_model:
        preferred = next((item for item in choices if item['model'] == starter_model), None)
    pending = config.get('default_model')
    default = (pending.get('model') if isinstance(pending, dict) else None) or (saved or {}).get('default_model')
    if isinstance(default, str):
        exact = default if ':' in default.rsplit('/', 1)[-1] else default + ':latest'
        candidates = [name for name in pins if name.casefold() == exact.casefold()]
    else:
        candidates = list(dict.fromkeys(([preferred['model']] if preferred else []) + list(pins)))
    for name in candidates:
        if name in pins and _file(c.nx, _manifest_path(store, name)) is not None:
            return Step('narrator', 'verify', f'Check {name} and its blob hashes in the selected store. Nothing will be replaced.',
                        str(store), model=name)
    if have_manifests or default or saved is None:
        return Step('narrator', 'manual', 'An existing library or narrator choice was left unchanged. Use Models to manage or verify it.', str(store))
    if preferred is None or preferred['model'] not in pins:
        return Step('narrator', 'manual', 'No pinned narrator fits the current recommendation. Choose a local GGUF or model in Models.', str(store))
    return Step('narrator', 'install', f'{preferred["label"]} · choose the memory window below.',
                str(store), preferred['bytes'], preferred['bytes'] + RESERVE, preferred['model'],
                context_tokens=wp.DEFAULT_CONTEXT, retained_bytes=preferred['bytes'],
                choices=tuple({k: item[k] for k in ('label', 'model', 'bytes', 'recommended')}
                              for item in choices if item['model'] in pins))


def _semantic_plan(c, semantic):
    # The installed backend inherits LOCALAPPDATA but strips custom PYTHONPATH/model overrides.
    path = Path(os.environ['LOCALAPPDATA']) / 'NEXUSDungeon/models/semantic' / semantic.MODEL_REVISION
    missing = []
    for name, (_, size, _) in semantic.MODEL_FILES.items():
        info = _file(c.nx, path / name)
        if info is None:
            missing.append(size)
        elif info.st_size != size:
            return Step('semantic', 'manual', 'Existing files have the wrong size. Setup will not replace them.', str(path))
    if any(find_spec(name) is None for name in ('onnxruntime', 'tokenizers', 'numpy')):
        return Step('semantic', 'manual', 'Optional CPU packages are not available in this launcher runtime. Basic text search still works.', str(path))
    if not missing:
        return Step('semantic', 'verify', 'Verify both pinned MiniLM files without loading ONNX.', str(path))
    size = sum(missing)
    return Step('semantic', 'install', 'Install missing pinned MiniLM files for CPU memory search.', str(path), size, size + RESERVE)


def _images_plan(c, gpu, detected_gpu, config, saved, remaining, low_end):
    selected = config.get('comfy_dir') or (saved or {}).get('comfy_dir')
    if not selected and (saved is None or (saved or {}).get('comfy_url', 'http://127.0.0.1:8188') != 'http://127.0.0.1:8188'):
        return Step('images', 'manual', 'An existing or unreadable image service setting was left unchanged. Open Models to manage ComfyUI.')
    comfy = c.comfy
    path = Path(selected) if selected else c.data / 'providers/ComfyUI_windows_portable'
    present = _dir(c.nx, path)
    files = [path / rel for rel in ('python_embeded/python.exe', 'ComfyUI/main.py', 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py')]
    files += [path / 'ComfyUI/models' / sub / name for sub, name, *_ in comfy.MODELS]
    for file in files:
        _file(c.nx, file)  # Reject unsafe paths before the lightweight inspect below.
    state = comfy.inspect(path)
    if state['portable'] and state['gguf_node'] and state['ready']:
        return Step('images', 'verify', 'Verify the pinned Qwen weights. Portable and node files are detected; GPU rendering is not tested.', str(path))
    if selected and path != c.data / 'providers/ComfyUI_windows_portable':
        return Step('images', 'manual', 'The selected ComfyUI is incomplete. Use its independent Install / complete or local files action.', str(path))
    if not gpu:
        return Step('images', 'manual', 'No supported NVIDIA CUDA or AMD Vulkan candidate detected. Use a verified existing portable folder in Models.', str(path))
    if present and not state['portable'] and next(path.iterdir(), None) is not None:
        return Step('images', 'manual', 'The automatic destination is not empty. Choose or repair an existing install in Models.', str(path))
    node = path / 'ComfyUI/custom_nodes/ComfyUI-GGUF'
    if not state['gguf_node'] and _dir(c.nx, node) and next(node.iterdir(), None) is not None:
        return Step('images', 'manual', 'An existing GGUF node folder is incomplete. Setup will not replace it.', str(path))
    if present and any(_file(c.nx, file) and not state['models'][file.name] for file in files[3:]):
        return Step('images', 'manual', 'An existing model has the wrong size. Automatic setup will not replace it.', str(path))
    size, disk = comfy.required_bytes(path, gpu)
    size += comfy.GGUF_WHEEL['bytes']
    disk += comfy.GGUF_WHEEL['bytes']
    if remaining is None or remaining < disk:
        return Step('images', 'manual', f'Illustrations need about {disk / GIB:.1f} GiB of confirmed free space after narrator setup. '
                    'Free space or use an existing ComfyUI in Models.', str(path))
    note = 'AMD’s portable build is available; actual Radeon support and rendering are untested.' if gpu == 'amd' else 'Install the pinned portable package, GGUF loader and Qwen illustration weights. No render is started.'
    if gpu != detected_gpu:
        note += ' This package was selected manually; a matching GPU was not detected.'
    if low_end:
        note += ' Not recommended on the Low-end profile; CPU narration does not require it.'
    return Step('images', 'install', note, str(path), size, disk, default_selected=False)


def build_plan(c, *, starter_model=None):
    from app import semantic_recall
    nx, hw, wp = c.nx, c.hardware or {}, c.provision
    config = nx.passive_launcher_config(c.data)  # Invalid settings are not 'Automatic'.
    saved = nx.passive_saved_settings(c.data)
    selected = config.get('hardware_profile')
    profile = selected if selected in wp.HARDWARE_PROFILES else wp.recommended_profile(hw) or 'automatic'
    label = wp.HARDWARE_PROFILES[profile][0] if profile in wp.HARDWARE_PROFILES else 'Automatic (no tier confirmed)'
    detected_gpu = c.comfy.describe_gpu(hw)
    preference = config.get('recommended_image_gpu')
    gpu = preference if preference in ('nvidia', 'amd') and hw.get('windows') and hw.get('arch') == 'amd64' else detected_gpu
    skipped = c._skipped()
    port, model_rows, _ = nx.passive_ollama(config, c.provider_port)

    def safe(key, check, skip=False):
        if skip:
            return Step(key, 'skip', 'Skipped in Components. You can show it again there.')
        try:
            return check()
        except (OSError, ValueError, SetupError) as error:
            return Step(key, 'manual', str(error))

    runtime = safe('runtime', lambda: _runtime_plan(c, hw, config, port))
    narrator = safe('narrator', lambda: _narrator_plan(c, hw, profile, config, saved, runtime, port, model_rows, starter_model))
    def voice():
        status = c.statuses['voice']
        if c.voice_estimate is None:
            return Step('voice', 'manual', 'Voice assets could not be safely planned. Verify them or choose local voice files.', status.location or '')
        if status.state == 'Verified assets':
            return Step('voice', 'verify', 'Check the installed Kokoro and eSpeak assets without synthesizing speech.', status.location or '')
        remaining, disk = c.voice_estimate
        return Step('voice', 'install', 'Install the pinned offline CPU voice. Cached pieces will be reused where supported.',
                    status.location or '', remaining, disk)

    semantic = safe('semantic', lambda: _semantic_plan(c, semantic_recall), 'semantic' in skipped)
    offline_voice = safe('voice', voice, 'voice' in skipped)
    low_end = profile == 'low_end' or wp.recommended_profile(hw) in (None, 'low_end')
    if low_end:
        semantic = replace(semantic, default_selected=False)
        offline_voice = replace(offline_voice, default_selected=False)
    remaining = hw.get('disk_free_bytes')
    if remaining is not None:
        remaining -= runtime.retained_bytes
        if narrator.path and Path(narrator.path).anchor.casefold() == c.data.anchor.casefold():
            remaining -= narrator.retained_bytes
    images = safe('images', lambda: _images_plan(c, gpu, detected_gpu, config, saved, remaining, low_end),
                  bool({'comfyui', 'illustrations'} & skipped))
    if images.mode in ('manual', 'skip'):
        images = replace(images, default_selected=False)
    return Plan(profile, label, gpu, detected_gpu, (runtime, narrator, semantic, offline_voice, images))


def _check_cancel(cancel):
    if cancel.is_set():
        raise SetupError('Setup cancelled.')


def _hash(nx, path, size, digest, progress, cancel):
    info = _file(nx, path)
    if info is None or info.st_size != size:
        raise SetupError(f'{path.name} is missing or has the wrong size. Existing files were not replaced.')
    done, checksum = 0, hashlib.sha256()
    with path.open('rb') as source:
        while block := source.read(4 << 20):
            _check_cancel(cancel)
            done += len(block)
            checksum.update(block)
            progress(f'Verifying {path.name} ({done:,} / {size:,} bytes)', done / size)
    if done != size or checksum.hexdigest() != digest:
        raise SetupError(f'{path.name} did not match its checksum. Existing files were not replaced.')


def verify_narrator(c, store, name, progress, cancel):
    path = _manifest_path(store, name)
    info = _file(c.nx, path)
    if info is None or info.st_size > 256 << 10:
        raise SetupError('The selected narrator manifest is missing or oversized.')
    with path.open('rb') as source:
        raw = source.read((256 << 10) + 1)
    try:
        if len(raw) > 256 << 10:
            raise ValueError('large manifest')
        manifest = json.loads(raw)
        layers = manifest['layers']
        if manifest['schemaVersion'] != 2 or not isinstance(layers, list) or not 0 < len(layers) <= 64:
            raise ValueError('invalid manifest')
        weights = [(row['size'], row['digest'][7:]) for row in layers if row.get('mediaType') == 'application/vnd.ollama.image.model']
        if weights != [_pins(c.provision)[name]]:
            raise ValueError('wrong weights')
        blobs = {}
        for row in (manifest['config'], *layers):
            digest, size = row['digest'], row['size']
            if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest) or type(size) is not int or not 0 <= size <= 32 * GIB:
                raise ValueError('invalid blob')
            if digest in blobs and blobs[digest] != size:
                raise ValueError('inconsistent blob')
            blobs[digest] = size
        if sum(blobs.values()) > 32 * GIB:
            raise ValueError('oversized manifest')
    except (AttributeError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise SetupError('The installed narrator manifest does not match the catalog pin. Use Models to inspect it; setup did not replace it.') from error
    for digest, size in blobs.items():
        _hash(c.nx, store / 'blobs' / digest.replace(':', '-'), size, digest[7:], progress, cancel)


def _ensure_disk(path, size):
    while not path.exists() and path.parent != path:
        path = path.parent
    if size and shutil.disk_usage(path).free < size:
        raise SetupError(f'Not enough free space on {path.anchor or path}; allow about {size / GIB:.1f} GiB or deselect an optional download.')


def semantic_plan(c):
    from app import semantic_recall as semantic
    step = _semantic_plan(c, semantic)
    return {'step': step.display(), 'review': Plan('memory', TITLES['semantic'], None, None, (step,)).review()['review']}, step


def install_semantic(c, step, progress, cancel):
    path = Path(step.path)
    _ensure_disk(path, step.disk_bytes)
    return _semantic(c, step, path, progress, cancel)


def _semantic(c, step, path, progress, cancel):
    from app import semantic_recall as semantic, voice_assets
    prefix = f'https://huggingface.co/{semantic.MODEL_REPOSITORY}/resolve/{semantic.MODEL_REVISION}/'
    for name, (remote, size, digest) in semantic.MODEL_FILES.items():
        target = path / name
        if _file(c.nx, target) is None and step.mode == 'install':
            def open_asset(*, offset=0, url=prefix+remote):
                _check_cancel(cancel)
                headers = {'User-Agent': 'NEXUS-Dungeon-Setup', 'Accept-Encoding': 'identity'}
                if offset:
                    headers['Range'] = f'bytes={offset}-'
                return urlopen(Request(url, headers=headers), timeout=30)

            voice_assets.install_pinned_file(target, progress, cancel, open_asset=open_asset,
                                             name=f'MiniLM {name}', size=size, sha256=digest)
        else:
            _hash(c.nx, target, size, digest, progress, cancel)
    return 'Pinned MiniLM files verified. CPU inference not tested.'


class Job:
    def __init__(self, plan, exclude):
        self.plan = plan
        self.narrator_context = None
        self.lock = Lock()
        self.rows = [dict(step.display(), state='skipped' if step.key in exclude or step.mode == 'skip' else
                          'manual' if step.mode == 'manual' else 'pending', label=step.note, fraction=None)
                     for step in plan.rows]

    def snapshot(self):
        with self.lock:
            return {'profile': self.plan.profile_label, 'rows': [dict(row) for row in self.rows]}

    def _update(self, index, **fields):
        with self.lock:
            self.rows[index].update(fields)

    def run(self, c, op, error_message):
        exe = None
        failures = []
        selected = sum(row['state'] == 'pending' for row in self.rows)
        done = 0
        for index, step in enumerate(self.plan.rows):
            if self.rows[index]['state'] != 'pending':
                continue
            if op.cancel.is_set():
                self._update(index, state='cancelled', label='Not run: setup cancelled.')
                continue

            def progress(label, fraction=None):
                self._update(index, state='working', label=label, fraction=fraction)
                op.progress(f'{TITLES[step.key]} ({done + 1}/{selected}): {label}', None)

            try:
                progress(step.note)
                if step.key == 'runtime' and step.mode in ('verify', 'install'):
                    _ensure_disk(c.data, step.disk_bytes)
                    exe = c.provision.provision_ollama(c.data, progress, op.cancel, offline_only=step.mode == 'verify')
                    if exe.parent != Path(step.path):
                        raise SetupError('The detected Ollama target changed. Review the setup again.')
                    label = 'Pinned managed runtime verified.'
                elif step.mode == 'existing':
                    label = step.note
                elif step.key == 'narrator':
                    label = self._narrator(c, step, exe, progress, op.cancel)
                elif step.key == 'voice':
                    if step.mode == 'install':
                        _ensure_disk(c.data, step.disk_bytes)
                        c.nx.recover_voice_pack(c.voice_assets, c.data, progress, op.cancel)
                    if not c.voice_assets.pack_ready(c.data):
                        raise SetupError('Voice assets failed verification. Use the separate voice setup action to recover them.')
                    label = 'Kokoro and eSpeak assets verified. Speech was not synthesized.'
                elif step.key == 'semantic':
                    label = install_semantic(c, step, progress, op.cancel)
                else:
                    label = self._images(c, step, progress, op.cancel)
                _check_cancel(op.cancel)
                self._update(index, state='existing' if step.mode == 'existing' else 'verified', label=label, fraction=1.0)
            except Exception as error:
                if op.cancel.is_set():
                    self._update(index, state='cancelled', label='Cancelled.')
                else:
                    label, technical = error_message(error, TITLES[step.key])
                    self._update(index, state='failed', label=label, technical=technical, fraction=None)
                    failures.append(TITLES[step.key])
            done += 1
        if failures and not op.cancel.is_set():
            raise SetupError('Setup needs attention: ' + ', '.join(failures) + '. See each result; verified files were kept.')
        manual = [TITLES[step.key] for step, row in zip(self.plan.rows, self.rows) if row['state'] == 'manual']
        return ('Automatic steps finished. Manual setup remains for: ' + ', '.join(manual) + '.' if manual else
                'Selected setup steps finished. No narrator, voice or image inference was run.')

    def _narrator(self, c, step, exe, progress, cancel):
        store = Path(step.path)
        if step.mode == 'install':
            if exe is None:
                raise SetupError('A pinned managed Ollama runtime is required before downloading this narrator.')
            _dir(c.nx, store)
            _dir(c.nx, store / 'blobs')
            manifests = store / 'manifests'
            if _dir(c.nx, manifests) and next(manifests.iterdir(), None) is not None:
                raise SetupError('The target library is no longer empty. No model was pulled; review the setup again.')
            _ensure_disk(store, step.disk_bytes)
            services = c.nx.Services(c.data)
            try:
                port = services.use_ollama(cancel, progress, lambda *_: exe, reuse=False, require_models=False)
                if services.ollama_store != store:
                    raise SetupError('The model folder changed. No model was pulled; review the setup again.')
                _check_cancel(cancel)
                c.provision.pull_model(f'http://{c.nx.LOOP}:{port}', step.model, progress, cancel)
                tags = c.nx.local_models(c.nx.call(port, '/api/tags'))
                if step.model.casefold() not in {name.casefold() for name in tags}:
                    raise SetupError('Ollama did not list the requested narrator after download.')
            finally:
                services.close()
        verify_narrator(c, store, step.model, progress, cancel)
        if step.mode == 'install' and self.narrator_context is not None:
            c._save_context(step.model, self.narrator_context)
        return f'Pinned weights and manifest blobs verified for {step.model}. Existing story settings were not changed.'

    def _images(self, c, step, progress, cancel):
        path, comfy = Path(step.path), c.comfy
        for sub, name, _, size, digest in comfy.MODELS:
            target = path / 'ComfyUI/models' / sub / name
            if _file(c.nx, target) is not None or step.mode == 'verify':
                _hash(c.nx, target, size, digest, progress, cancel)
        _check_cancel(cancel)
        if step.mode == 'install':
            _ensure_disk(path, step.disk_bytes)
            cache = c.data / 'downloads/comfyui'
            for folder in (cache, path, path.with_name(path.name + '.extracting')):
                _dir(c.nx, folder)
            for rel in ('python_embeded/python.exe', 'ComfyUI/main.py', 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py'):
                _file(c.nx, path / rel)
            comfy.install(path, self.plan.gpu, cache, progress, cancel)
        state = comfy.inspect(path)
        if not (state['portable'] and state['gguf_node'] and state['ready']):
            raise SetupError('ComfyUI is incomplete. Open Models to repair or choose a folder.')
        _check_cancel(cancel)
        # Adopt only the setup-owned folder when it wasn't already selected. No saved image paths are replaced.
        config = c.nx.passive_launcher_config(c.data)
        saved = c.nx.passive_saved_settings(c.data)
        if (path == c.data / 'providers/ComfyUI_windows_portable' and saved is not None
                and not (config.get('comfy_dir') or saved.get('comfy_dir'))):
            c.nx.update_launcher(c.data, comfy_dir=str(path))
            if c.nx.passive_launcher_config(c.data).get('comfy_dir') != str(path):
                raise SetupError('Could not verify the ComfyUI selection for next Play.')
        return 'Pinned illustration weights verified. Portable runtime and GGUF node files detected; no image was rendered.'
