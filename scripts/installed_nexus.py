"""Per-user Windows desktop supervisor for the existing NEXUS UI and API."""
from __future__ import annotations

import argparse
import contextlib
import ctypes as ct
from ctypes import wintypes as w
import hashlib
import http.client
from importlib.util import find_spec
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
LOOP = '127.0.0.1'
DESKTOP = ROOT / 'desktop/NEXUS-Dungeon.exe'


def default_data() -> Path:
    return Path(os.environ['LOCALAPPDATA']) / 'NEXUSDungeon' / 'UserData'


def instance_url(data):
    try:
        url = json.loads((data / 'instance.json').read_bytes())['url']
        match = re.fullmatch(r'http://127\.0\.0\.1:(\d{1,5})/', url)
        return url if match and 1024 <= int(match[1]) <= 65535 else None
    except (OSError, ValueError, TypeError, KeyError):
        return None


class Instance:
    """Exclusive per-data-folder ownership, automatically revoked on crash."""
    def __init__(self, data):
        self.data = data
        self.acquired = False

    def __enter__(self):
        self.data.mkdir(parents=True, exist_ok=True)
        self.file = (self.data / '.instance-lock').open('a+b')
        if os.name == 'nt':
            import msvcrt
            self.file.seek(0)
            try:
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                self.acquired = True
            except OSError:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.acquired = True
            except BlockingIOError:
                pass
        return self

    def __exit__(self, *_):
        self.file.close()

    def request_activation(self):
        """Nudge the owner of this data folder, without trusting a saved PID/URL."""
        with contextlib.suppress(FileExistsError):
            with (self.data / 'activate-request').open('xb'):
                pass

    def consume_activation(self):
        try:
            (self.data / 'activate-request').unlink()
        except (FileNotFoundError, PermissionError):  # Windows may still have the request open.
            return False
        return True


def runtime_env(data, ollama, env=None):
    windows = {k.upper(): v for k, v in (os.environ if env is None else env).items() if k.upper() in {
        'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'TEMP', 'TMP', 'USERPROFILE',
        'LOCALAPPDATA', 'APPDATA', 'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMDATA', 'NUMBER_OF_PROCESSORS',
    }}
    system = Path(windows.get('SYSTEMROOT', r'C:\Windows'))
    windows['PATH'] = os.pathsep.join(map(str, [ROOT / 'runtime/node', system / 'System32', system]))
    return {**windows, 'NEXUS_DB_PATH': str(data / 'nexus.db'), 'NEXUS_OLLAMA_URL': ollama,
            'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'NO_PROXY': LOOP}


def reserve_port():
    binding = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if os.name == 'nt':
            binding.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        binding.bind((LOOP, 0))
        return binding
    except BaseException:
        binding.close()
        raise


def call(port, path, body=None, *, method=None, timeout: float = 2, raw=False) -> Any:
    with contextlib.closing(http.client.HTTPConnection(LOOP, port, timeout=timeout)) as conn:
        data = json.dumps(body).encode() if body is not None else None
        conn.request(method or ('POST' if data is not None else 'GET'), path, data,
                     {'Content-Type': 'application/json'})
        with conn.getresponse() as response:
            value = response.read(2 * 1024 * 1024 + 1)
            if response.status >= 300 or len(value) > 2 * 1024 * 1024:
                raise RuntimeError(f'Local service returned HTTP {response.status} for {path}.')
            return value if raw else json.loads(value)


def write_json(path, value):
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        temp.write_text(json.dumps(value), encoding='utf-8')
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class OwnedJob:
    """Windows automatically terminates only this supervisor's process tree."""
    def __init__(self):
        self.handle = None
        if os.name != 'nt':
            return
        kernel = ct.WinDLL('kernel32', use_last_error=True)
        self.kernel = kernel
        kernel.CreateJobObjectW.argtypes = (ct.c_void_p, w.LPCWSTR)
        kernel.CreateJobObjectW.restype = w.HANDLE
        kernel.SetInformationJobObject.argtypes = (w.HANDLE, ct.c_int, ct.c_void_p, w.DWORD)
        kernel.SetInformationJobObject.restype = w.BOOL
        kernel.AssignProcessToJobObject.argtypes = (w.HANDLE, w.HANDLE)
        kernel.AssignProcessToJobObject.restype = w.BOOL
        kernel.CloseHandle.argtypes = (w.HANDLE,)
        kernel.CloseHandle.restype = w.BOOL

        class Basic(ct.Structure):
            _fields_ = [('process_time', ct.c_int64), ('job_time', ct.c_int64), ('flags', w.DWORD),
                        ('min_ws', ct.c_size_t), ('max_ws', ct.c_size_t), ('process_limit', w.DWORD),
                        ('affinity', ct.c_size_t), ('priority', w.DWORD), ('scheduling', w.DWORD)]

        class Extended(ct.Structure):
            _fields_ = [('basic', Basic), ('io', ct.c_uint64 * 6), ('limits', ct.c_size_t * 4)]

        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        info = Extended()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(self.handle, 9, ct.byref(info), ct.sizeof(info)):
            error = ct.WinError(ct.get_last_error())
            self.close()
            raise error

    def assign(self, process):
        if self.handle and not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise ct.WinError(ct.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def local_models(data):
    return [item['name'] for item in data.get('models', [])
            if isinstance(item, dict) and isinstance(item.get('name'), str)
            and not item.get('remote_host') and not item.get('remote_model')
            and isinstance(item.get('size', 1), int) and item.get('size', 1) > 0 and 'cloud' not in item['name'].rsplit(':', 1)[-1].lower()]


def loopback_ollama_port(value, *, default=11434):
    """Accept local HTTP origins only, not arbitrary URLs or credentials."""
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'(?:http://)?(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?/?', value.strip(), re.I)
    port = int(match[1] or default) if match else 0
    return port if 1 <= port <= 65535 else None


def system_ollama_exe():
    for key, sub in (('LOCALAPPDATA', 'Programs/Ollama'), ('PROGRAMFILES', 'Ollama')):
        if os.environ.get(key):
            exe = Path(os.environ[key]) / sub / 'ollama.exe'
            if exe.is_file():
                return exe
    return None


class Services:
    def __init__(self, data):
        self.data = data
        self.logs = data / 'logs'
        self.logs.mkdir(parents=True, exist_ok=True)
        self.job = OwnedJob()
        self.children = {}
        self.signal = data / ('stop-backend-' + uuid.uuid4().hex)
        self.backend_stop = self.signal
        self.ollama_source = None
        self.ollama_store = None

    def launch(self, name, args, env, cwd=ROOT):
        log = self.logs / f'{name}.log'
        if log.exists() and log.stat().st_size > 4 * 1024 * 1024:
            log.replace(log.with_suffix('.previous.log'))
        with log.open('ab') as stream:
            process = subprocess.Popen(list(map(str, args)), env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                       stdout=stream, stderr=subprocess.STDOUT,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            self.job.assign(process)
        except OSError:
            process.kill()
            process.wait(timeout=5)
            raise
        self.children[name] = process
        return process

    def ready(self, name, check, cancel, seconds=25):
        stop = time.monotonic() + seconds
        while time.monotonic() < stop and not cancel.is_set():
            if self.children[name].poll() is not None:
                raise RuntimeError(f'{name} stopped unexpectedly. See {name}.log in the log folder.')
            try:
                if check():
                    return
            except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                pass
            cancel.wait(.25)
        raise RuntimeError(f'{name} did not become ready. See {name}.log, then retry.')

    def start_app(self, ollama, cancel, *, fake=False, context=None):
        py = ROOT / 'runtime/python/python.exe'
        node = ROOT / 'runtime/node/node.exe'
        if not (py.is_file() and node.is_file() and (ROOT / 'frontend/dist/index.html').is_file()):
            raise RuntimeError('Installed app files are missing. Run the installer again; your adventures are not removed.')
        env = runtime_env(self.data, ollama)
        if context is not None:
            env['NEXUS_INSTALLED_CONTEXT'] = str(context)
            env['NEXUS_MODEL_CONTEXTS'] = json.dumps(getattr(self, 'model_contexts', {}))
            if getattr(self, 'rp_5080', False) is True:
                env['NEXUS_RP_5080'] = '1'
        if fake:
            env.update(NEXUS_FAKE_MODEL='1', NEXUS_FAKE_DISCOVER='1')
        with reserve_port() as back, reserve_port() as front:
            api, ui = back.getsockname()[1], front.getsockname()[1]
            back.close()
            self.launch('backend', [py, '-s', Path(__file__), '--serve', str(api), self.signal], env, ROOT / 'backend')
            self.ready('backend', lambda: call(api, '/api/health') == {'status': 'ok'}, cancel, 40)
            front.close()
        process = self.launch('reader', [node, ROOT / 'frontend/scripts/serve-ui.mjs'],
                              {**env, 'NEXUS_UI_HOST': LOOP, 'NEXUS_API_PORT': str(api), 'NEXUS_UI_PORT': str(ui)})
        self.ready('reader', lambda: call(ui, '/__nexus_ui_health')['pid'] == process.pid, cancel)
        self.api, self.ui = api, ui
        self.url = f'http://{LOOP}:{ui}/'

    def desktop(self, *, smoke=False):
        args = [DESKTOP, self.url, self.data / 'webview']
        if smoke:
            args.append('--smoke')
        return self.launch('desktop', args, runtime_env(self.data, ''))

    def use_ollama(self, cancel, status, provision, *, reuse=True, allow_provision=True, require_models=True):
        import windows_provision
        config = read_launcher(self.data)
        models = windows_provision.default_model_dir(self.data)
        external = config.get('ollama_address') if reuse else None
        configured_port = loopback_ollama_port(external or windows_provision.ollama_setting('OLLAMA_HOST'))
        if external and configured_port is None:
            raise RuntimeError('Enter a local Ollama address, such as http://127.0.0.1:11434.')
        # A folder explicitly chosen for the managed provider must not be
        # silently ignored in favor of a server with an undisclosed store.
        ports = (configured_port,) if external else tuple(dict.fromkeys(p for p in (configured_port, 11434) if p))
        if reuse and (external or not config.get('model_dir')):
            for port in ports:
                try:
                    version = call(port, '/api/version')
                    if isinstance(version, dict) and version.get('version'):
                        tags = call(port, '/api/tags')
                        if isinstance(tags, dict) and isinstance(tags.get('models'), list) and (not require_models or local_models(tags)):
                            self.ollama_source, self.ollama_store = 'external', None
                            status(f'Reusing Ollama at {LOOP}:{port} without downloading.', None)
                            return port
                except (OSError, ValueError, RuntimeError, http.client.HTTPException):
                    pass
        if external:
            raise RuntimeError('The selected local Ollama server is offline or has no local models. Start it or change the address. Nothing was downloaded.')
        if cancel.is_set():
            raise windows_provision.ProvisionCancelled('Ollama setup cancelled.')
        exe = system_ollama_exe() if reuse else None
        if exe is None:
            exe = (provision(self.data, status, cancel) if allow_provision else
                   windows_provision.provision_ollama(self.data, status, cancel, offline_only=True))
        with reserve_port() as binding:
            port = binding.getsockname()[1]
        models.mkdir(parents=True, exist_ok=True)
        env = runtime_env(self.data, f'http://{LOOP}:{port}')
        env.update(OLLAMA_HOST=f'{LOOP}:{port}', OLLAMA_MODELS=str(models), OLLAMA_NO_CLOUD='1',
                   OLLAMA_NOPRUNE='1', OLLAMA_NOHISTORY='1',
                   OLLAMA_KEEP_ALIVE='-1', OLLAMA_NUM_PARALLEL='1', OLLAMA_FLASH_ATTENTION='1',
                   OLLAMA_KV_CACHE_TYPE='q8_0')
        env['OLLAMA_VULKAN'] = '1' if (Path(exe).parent / 'lib/ollama/vulkan/ggml-vulkan.dll').is_file() else '0'
        self.launch('ollama', [exe, 'serve'], env, Path(exe).parent)
        self.ready('ollama', lambda: bool(call(port, '/api/version').get('version')), cancel, 50)
        self.ollama_source, self.ollama_store = 'managed', models
        return port

    def close(self):
        backend = self.children.get('backend')
        if backend and backend.poll() is None:
            self.signal.touch()
            try:
                backend.wait(timeout=14)
            except subprocess.TimeoutExpired:
                pass
        self.job.close()
        for process in reversed(list(self.children.values())):
            if process.poll() is None:
                with contextlib.suppress(OSError):
                    process.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=5)
        self.signal.unlink(missing_ok=True)


def serve(port, stop_file):
    # Running this entrypoint with the bundled executable does not need PATH Python.
    import asyncio
    import uvicorn
    sys.path.insert(0, str(ROOT / 'backend'))

    async def run():
        server = uvicorn.Server(uvicorn.Config('app.main:app', host=LOOP, port=port,
                                              timeout_graceful_shutdown=6))

        async def monitor():
            while not stop_file.exists():
                await asyncio.sleep(.2)
            server.should_exit = True

        task = asyncio.create_task(monitor())
        try:
            await server.serve()
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return 0 if server.started else 1

    return asyncio.run(run())


def installed_test(data, use_real=False):
    """Smoke the installed files, including narration, memory, and reopening."""
    if data.resolve() == default_data().resolve() or (data / 'nexus.db').exists():
        raise RuntimeError('Installer smoke requires a new disposable --data-dir.')
    cancel = threading.Event()
    ollama = 'http://127.0.0.1:11434'
    with Instance(data) as lock:
        if not lock.acquired:
            raise RuntimeError('Test storage is already in use.')
        provider = None
        try:
            if use_real:
                import windows_provision as provider_setup
                provider = Services(data)
                say = lambda text, _: print(text, flush=True)
                port = provider.use_ollama(cancel, say, provider_setup.provision_ollama, reuse=False)
                ollama = f'http://{LOOP}:{port}'
                provider_setup.pull_model(ollama, 'gemma3:1b', say, cancel)
            for index in (0, 1):
                services = Services(data)
                try:
                    services.start_app(ollama, cancel, fake=not use_real, context=4096)
                    ui = services.ui
                    assert b'NEXUS' in call(ui, '/', raw=True)
                    assert call(ui, '/api/health') == {'status': 'ok'}
                    if index == 0:
                        assert services.desktop(smoke=True).wait(timeout=45) == 0, 'Desktop reader did not render'
                        model = 'gemma3:1b' if use_real else 'fake-model'
                        call(ui, '/api/settings', {'default_model': model}, method='PUT')
                        aid = call(ui, '/api/adventures', {'title': 'Installer smoke', 'opening': 'Mira puts the cobalt key down.'})['id']
                        call(ui, f'/api/adventures/{aid}', {'context_tokens': 4096, 'max_tokens': 80, 'track_state': not use_real,
                             'auto_summarize': False}, method='PATCH')
                        path = f'/api/adventures/{aid}'
                        wire = call(ui, path + '/actions', {'action_type': 'do', 'content': 'Inspect the key.'}, timeout=150, raw=True)
                        events = [json.loads(line[6:]) for line in wire.decode().splitlines() if line.startswith('data: ')]
                        assert events[-1]['type'] == 'done' and events[-1]['message_id'], events[-1]
                        head = call(ui, path + '/story')['head_id']
                        call(ui, path + '/canon', {'head_id': head, 'passage_id': head, 'text': 'The cobalt key remains on the desk.'})
                        if not use_real:
                            retry = call(ui, path + '/retry', method='POST', raw=True, timeout=30)
                            assert any(json.loads(line[6:]).get('type') == 'done'
                                       for line in retry.decode().splitlines() if line.startswith('data: '))
                            branch = call(ui, path + '/story')
                            assert branch['head_id'] != head and len(branch['path'][-1]['sibling_ids']) == 2
                            call(ui, path + '/select', {'message_id': head})
                    else:
                        assert call(ui, path + '/story')['head_id'] == head
                        assert call(ui, path + '/canon')['corrections'][0]['text'] == 'The cobalt key remains on the desk.'
                        prompt = call(ui, path + '/memory')['prompt']
                        assert any('The cobalt key remains on the desk.' in row['content'] for row in prompt)
                finally:
                    services.close()
                assert all(child.poll() is not None for child in services.children.values()), 'An owned process did not stop'
                for port in (ui, services.api):
                    for _ in range(25):  # Windows can briefly retain a listener after process exit.
                        with socket.socket() as probe:
                            probe.settimeout(.2)
                            if probe.connect_ex((LOOP, port)) != 0:
                                break
                        time.sleep(.1)
                    else:
                        raise RuntimeError('An owned service still has an open port')
            print('PASS: installed reader/API, narration, durable canon, reopening, owned service shutdown.', flush=True)
        finally:
            if provider:
                provider.close()


def read_launcher(data):
    try:
        value = json.loads((data / 'launcher.json').read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def update_launcher(data, **changes):
    config = read_launcher(data)
    for key, value in changes.items():
        if value is None:
            config.pop(key, None)
        else:
            config[key] = value
    data.mkdir(parents=True, exist_ok=True)
    write_json(data / 'launcher.json', config)


def apply_default_model(api, model, keep_existing):
    """Make `model` the narrator for new adventures.

    With keep_existing, adventures that followed the old default are pinned to
    it first, so their narrator does not change behind the player's back.
    """
    old = call(api, '/api/settings').get('default_model') or ''
    pinned = 0
    if keep_existing and old and old != model:
        for adventure in call(api, '/api/adventures', timeout=10):
            if not adventure.get('model_name'):
                call(api, f'/api/adventures/{adventure["id"]}', {'model_name': old}, method='PATCH')
                pinned += 1
    call(api, '/api/settings', {'default_model': model}, method='PUT')
    return pinned


def install_voice_pack(assets, data, progress, cancel):
    if not assets.pack_ready(data):
        assets.install_pack(data, progress, cancel)


def prepare_narrator(services, port, recommendation, progress, cancel):
    """Play reuses an available local narrator. Model changes are explicit in Models."""
    import windows_provision

    tags = local_models(call(port, '/api/tags'))
    if services.ollama_store is not None:
        verified = windows_provision.present_store_models(services.ollama_store, tags)
        if tags and not verified:
            raise RuntimeError('The selected model folder has incomplete or invalid model files. Check Models. Nothing was downloaded.')
        tags = verified
    if tags:
        return tags, None
    if services.ollama_source == 'external':
        raise RuntimeError('The existing Ollama server no longer lists a local narrator. Check Models. Nothing was downloaded.')
    if services.ollama_store is not None and windows_provision.store_models(services.ollama_store):
        raise RuntimeError('Ollama did not list a usable model from the selected folder although it contains model manifests. Check the model files, or choose another folder. Nothing was downloaded.')
    if not recommendation:
        raise RuntimeError('No local model is available and no automatic recommendation fits. Open Models to choose a local source.')
    model = recommendation['model']
    windows_provision.pull_model(f'http://{LOOP}:{port}', model, progress, cancel)
    tags = local_models(call(port, '/api/tags'))
    if services.ollama_store is not None:
        tags = windows_provision.present_store_models(services.ollama_store, tags)
    if model.casefold() not in {tag.casefold() for tag in tags}:
        raise RuntimeError('The model download did not finish. Click Retry setup to resume it.')
    return tags, model


def launch_session(data, services, rec, progress, cancel, *, stage=None, on_port=None):
    """Play: reuse/provision Ollama, start backend + reader, then open the reader window.

    Shared by the Tk and WebView2 launchers so both start services identically.
    Returns False when cancelled before the reader opened.
    """
    import windows_provision as provision
    stage = stage or (lambda _name: None)
    progress('Preparing the local narrator…', None)
    port = services.use_ollama(cancel, progress, provision.provision_ollama)
    if on_port:
        on_port(port)
    base = f'http://{LOOP}:{port}'
    stage('narrator')
    tags, model = prepare_narrator(services, port, rec, progress, cancel)
    if cancel.is_set():
        return False
    progress('Opening NEXUS Dungeon…', None)
    stage('app')
    launcher_config = read_launcher(data)
    pending = launcher_config.get('default_model')
    pending = pending if isinstance(pending, dict) else {}
    requested = pending.get('model')
    matching = next((name for name in tags if isinstance(requested, str) and name.casefold() == requested.casefold()), None)
    # Keep the selected narrator's context on subsequent launches with multiple installed models.
    saved = (passive_saved_settings(data) or {}).get('default_model')
    selected = matching or next((tag for tag in tags if isinstance(saved, str) and tag.casefold() == saved.casefold()), model)
    services.model_contexts = {name.casefold(): provision.setup_context(tags, name, config=launcher_config)
                               for name in tags}
    services.start_app(base, cancel, context=provision.setup_context(tags, selected, config=launcher_config))
    cfg = call(services.api, '/api/settings')
    if matching and matching != cfg.get('default_model'):
        apply_default_model(services.api, matching, pending.get('keep_existing', True))
        if call(services.api, '/api/settings').get('default_model') != matching:
            raise RuntimeError('NEXUS could not verify the selected narrator setting. Retry Play.')
    elif default := choose_narrator_default(tags, cfg.get('default_model'), model):
        call(services.api, '/api/settings', {'default_model': default}, method='PUT')
        if call(services.api, '/api/settings').get('default_model') != default:
            raise RuntimeError('NEXUS could not verify the selected narrator setting. Retry Play.')
    pending_comfy = read_launcher(data).get('comfy_dir')
    if isinstance(pending_comfy, str) and pending_comfy:
        call(services.api, '/api/settings', {'comfy_dir': pending_comfy}, method='PUT')
    update_launcher(data, default_model=None, comfy_dir=None)
    services.desktop()
    return True


def choose_narrator_default(tags, saved, explicitly_downloaded):
    from app.defaults import preferred_narrator
    if saved:
        return None
    return explicitly_downloaded or preferred_narrator(tags)


def narrator_label(name: str) -> str:
    from app.defaults import ORION_ALIAS, ORION_SOURCE
    from windows_provision import MEROMERO
    labels = {ORION_ALIAS: 'Orion 26B (NEXUS alias)', ORION_SOURCE.casefold(): 'Orion 26B (upstream)',
              MEROMERO['model'].casefold(): 'MeroMero 26B'}
    return labels.get(name.casefold(), name if len(name) <= 58 else name[:55] + '…')


def _narrator_metadata(name, shown):
    from scripts.configure_narrator import model_weight_digest
    details = shown.get('details') or {}
    info = shown.get('model_info') or {}
    arch = info.get('general.architecture') or details.get('family') or ''
    template = shown.get('template') or ''
    special_tokens = {token: value for token in ('bos', 'eos', 'eot', 'eom', 'padding', 'separator')
                      if type(value := info.get(f'tokenizer.ggml.{token}_token_id')) is int}
    return {'model': name, 'weight_digest': model_weight_digest(shown), 'architecture': arch,
            'quantization': details.get('quantization_level'), 'trained_context': info.get(f'{arch}.context_length'),
            'capabilities': shown.get('capabilities') or [], 'renderer': shown.get('renderer'), 'special_tokens': special_tokens,
            'template_source': shown.get('template_source'), 'template_sha256': hashlib.sha256(template.encode()).hexdigest() if template else None,
            'system_instruction': bool(shown.get('system')), 'parameters': shown.get('parameters') or ''}


def _require_unused_alias(port, alias, tags=None):
    tags = call(port, '/api/tags') if tags is None else tags
    names = {alias.casefold(), alias.removesuffix(':latest').casefold()}
    names |= {prefix + name for prefix in ('registry.ollama.ai/library/', 'library/') for name in names}
    for row in tags.get('models', []):
        name = row.get('name') or row.get('model') or ''
        if name.casefold() in names:
            raise ValueError(f'The alias {alias} already exists. Choose a different name.')


def _blob_request(port, digest, body=None, *, size=None):
    if type(port) is not int or not 1 <= port <= 65535 or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        raise ValueError('Invalid loopback port or local blob digest.')
    path = '/api/blobs/' + digest
    with contextlib.closing(http.client.HTTPConnection(LOOP, port, timeout=30)) as conn:
        headers = {'Content-Type': 'application/octet-stream', 'Content-Length': str(size)} if body is not None else {}
        conn.request('HEAD' if body is None else 'POST', path, body=body, headers=headers)
        with conn.getresponse() as response:
            if body is None and response.status == 404:
                return False
            if response.status not in ({200} if body is None else {200, 201}):
                raise RuntimeError(f'Local Ollama returned HTTP {response.status} for the model blob. Check provider compatibility and available disk space.')
            return True


def _narrator_operation(cancel, deadline):
    if cancel.is_set():
        raise RuntimeError('Narrator setup cancelled.')
    if time.monotonic() >= deadline:
        raise RuntimeError('Narrator setup timed out. Refresh Models before retrying.')


def _create_verified_narrator(port, plan):
    from scripts.configure_narrator import verify_gguf_readback
    name = plan['model']
    created = call(port, '/api/create', plan, timeout=120)
    if created.get('error') or created.get('status') != 'success':
        raise RuntimeError('Ollama did not confirm the narrator import. Refresh Models before retrying.')
    shown = call(port, '/api/show', {'model': name}, timeout=15)
    verify_gguf_readback(shown, plan)
    return _narrator_metadata(name, shown)


def configure_orion_narrator(port, source, cancel):
    from app.defaults import ORION_ALIAS, ORION_SOURCE
    from scripts.configure_narrator import gguf_plan, model_weight_digest
    if source.casefold() != ORION_SOURCE.casefold():
        raise ValueError('Choose the supported upstream Orion 26B model first.')
    deadline = time.monotonic() + 180
    _narrator_operation(cancel, deadline)
    tags = call(port, '/api/tags')
    _require_unused_alias(port, ORION_ALIAS, tags)
    if source not in local_models(tags):
        raise RuntimeError('The selected Ollama server does not list this exact local Orion model.')
    shown = call(port, '/api/show', {'model': source}, timeout=15)
    digest = model_weight_digest(shown)
    if (shown.get('remote_host') or shown.get('remote_model') or not digest
            or (shown.get('details') or {}).get('family') != 'gemma4'
            or (shown.get('details') or {}).get('format') != 'gguf'
            or 'completion' not in (shown.get('capabilities') or [])
            or not _blob_request(port, digest)):
        raise RuntimeError('The local Orion text weights could not be verified. Nothing was downloaded.')
    _narrator_operation(cancel, deadline)
    _require_unused_alias(port, ORION_ALIAS)
    _narrator_operation(cancel, deadline)
    return _create_verified_narrator(port, gguf_plan(digest, ORION_ALIAS, gemma4=True))


def _gguf_source(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or path.suffix.casefold() != '.gguf':
        raise ValueError('Choose an absolute path to a local .gguf file.')
    if os.name == 'nt':
        if not re.fullmatch(r'[A-Za-z]:\\', path.anchor) or any(':' in p for p in path.parts[1:]):
            raise ValueError('Choose a .gguf file on a local drive, not a network or device path.')
        drive_type = ct.WinDLL('kernel32', use_last_error=True).GetDriveTypeW
        drive_type.argtypes, drive_type.restype = (w.LPCWSTR,), w.UINT
        if drive_type(path.anchor) not in (2, 3, 5, 6):  # removable, fixed, optical, RAM
            raise ValueError('Choose a .gguf file on a local drive, not a mapped network drive.')
    def no_reparse(entry):
        info = entry.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Choose a .gguf file without links or redirected folders.')
        return info
    for entry in reversed(path.parents):
        no_reparse(entry)
    if not stat.S_ISREG(no_reparse(path).st_mode):
        raise ValueError('Choose a regular .gguf file.')
    return path


def _gguf_architecture(stream, size):
    """Bounded little-endian GGUF v2/v3 metadata; Ollama validates tensor data."""
    limit = min(size, 64 << 20)
    bad = 'Expected one complete text-model GGUF file (not a split, adapter or projector).'
    scalars = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    def take(count, *, skip=False):
        if count < 0 or stream.tell() + count > limit:
            raise ValueError(bad)
        if skip:
            stream.seek(count, os.SEEK_CUR)
            return b''
        value = stream.read(count)
        if len(value) != count:
            raise ValueError(bad)
        return value
    def number(count):
        return int.from_bytes(take(count), 'little')
    def short_string():
        length = number(8)
        if length > 65535:
            raise ValueError(bad)
        return take(length)

    magic, version, tensors, fields = struct.unpack('<4sIQQ', take(24))
    if magic != b'GGUF' or version not in (2, 3) or not tensors or not 1 <= fields <= 65536:
        raise ValueError(bad)
    meta = {}
    text_array_budget = 2_000_000
    for _ in range(fields):
        key = short_string()
        kind = number(4)
        if key in (b'general.architecture', b'general.type', b'split.count', b'split.no'):
            if key in meta:
                raise ValueError(bad)
            if key.startswith(b'general.') and kind == 8:
                meta[key] = short_string()
            elif key.startswith(b'split.') and kind in (2, 4, 10):
                meta[key] = number(scalars[kind])
            else:
                raise ValueError(bad)
        elif kind == 8:
            take(number(8), skip=True)
        elif kind == 9:
            inner, count = number(4), number(8)
            if inner == 8:
                text_array_budget -= count
                if text_array_budget < 0:
                    raise ValueError(bad)
                for _ in range(count):
                    take(number(8), skip=True)
            elif inner in scalars:
                take(count * scalars[inner], skip=True)
            else:
                raise ValueError(bad)
        elif kind in scalars:
            take(scalars[kind], skip=True)
        else:
            raise ValueError(bad)
    arch = meta.get(b'general.architecture', b'')
    if (not re.fullmatch(rb'[a-z0-9_-]{1,48}', arch) or arch == b'clip' or stream.tell() >= size
            or meta.get(b'general.type', b'model') != b'model' or meta.get(b'split.count', 1) != 1
            or meta.get(b'split.no', 0) != 0):
        raise ValueError(bad)
    return arch.decode('ascii')


def _manual_narrator_alias(alias):
    from app.defaults import ORION_ALIAS
    from scripts.configure_narrator import local_alias
    alias = local_alias(alias)
    if alias == ORION_ALIAS:
        raise ValueError('This name is reserved for the local Orion configuration. Choose another name or use Configure Orion.')
    return alias


def import_gguf_narrator(port, path, alias, progress, cancel, *, store=None):
    """Import one user-selected GGUF via official Ollama APIs, without running it."""
    from scripts.configure_narrator import gguf_plan
    alias = _manual_narrator_alias(alias)
    deadline = time.monotonic() + 1200
    _narrator_operation(cancel, deadline)
    with _gguf_source(path).open('rb') as stream:
        before = os.fstat(stream.fileno())
        size = before.st_size
        if not stat.S_ISREG(before.st_mode) or not 24 <= size <= 256 << 30:
            raise ValueError('Expected one local GGUF file between 24 bytes and 256 GiB.')
        architecture = _gguf_architecture(stream, size)
        _require_unused_alias(port, alias)

        def chunks(label):
            stream.seek(0)
            remaining = size
            last_update = 0.0
            while remaining:
                _narrator_operation(cancel, deadline)
                data = stream.read(min(1 << 20, remaining))
                if not data:
                    raise RuntimeError('The GGUF changed during import. Choose a stable local file.')
                yield data
                remaining -= len(data)
                now = time.monotonic()
                if now - last_update >= .2 or not remaining:
                    progress(label, (size - remaining) / size)
                    last_update = now
            after = os.fstat(stream.fileno())
            if size != after.st_size or before.st_mtime_ns != after.st_mtime_ns:
                raise RuntimeError('The GGUF changed during import. Choose a stable local file.')

        sha = hashlib.sha256()
        for data in chunks('Checking the local GGUF…'):
            sha.update(data)
        _narrator_operation(cancel, deadline)
        digest = 'sha256:' + sha.hexdigest()
        if not _blob_request(port, digest):
            if store is not None and shutil.disk_usage(store).free < size + (128 << 20):
                raise RuntimeError('Not enough free space in the active Ollama model folder for this GGUF.')
            _blob_request(port, digest, chunks('Copying the GGUF into local Ollama…'), size=size)
        else:
            progress('Reusing the exact GGUF already in Ollama.', None)
        _narrator_operation(cancel, deadline)
        _require_unused_alias(port, alias)
        _narrator_operation(cancel, deadline)
        progress('Registering the narrator with Ollama and checking it…', None)
        return _create_verified_narrator(port, gguf_plan(digest, alias, gemma4=architecture == 'gemma4'))


class ComponentStatus(NamedTuple):
    state: str
    detail: str
    location: str = ''
    size: int | None = None


def app_component_status():
    """Check the installed payload and the host's version query, never start the reader."""
    files = {'desktop host': DESKTOP, 'Python': ROOT / 'runtime/python/python.exe',
             'Node.js': ROOT / 'runtime/node/node.exe', 'reader': ROOT / 'frontend/dist/index.html',
             'reader server': ROOT / 'frontend/scripts/serve-ui.mjs', 'backend': ROOT / 'backend/app/main.py',
             'mechanics': ROOT / 'backend/scripts/script-runtime/worker.mjs'}
    missing = [name for name, path in files.items() if not path.is_file()]
    app = ComponentStatus('Incomplete', f'Missing: {", ".join(missing)}. Run Repair from your local NEXUS Setup.', str(ROOT)) if missing else (
        ComponentStatus('Installed', 'Required entry points found. Startup and payload integrity have not been tested.', str(ROOT)))
    if 'desktop host' in missing:
        return app, ComponentStatus('Unknown', 'The desktop host is missing, so WebView2 could not be checked. Repair NEXUS Setup.')
    try:
        result = subprocess.run([DESKTOP, '--check-runtime'], timeout=10, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).returncode
    except (OSError, subprocess.TimeoutExpired):
        result = None
    if result == 0:
        return app, ComponentStatus('Ready', 'The host detected WebView2. Reader rendering has not been tested.')
    if result == 2:
        return app, ComponentStatus('Unavailable', 'The host could not find a usable WebView2 Runtime. Repair NEXUS Setup.')
    return app, ComponentStatus('Unknown', 'The WebView2 check did not complete. Recheck or repair NEXUS Setup.')


def local_path_info(path):
    """Check a local path without following junctions, UNC or offline/cloud files.

    Return None for missing, raise OSError for paths we cannot inspect safely.
    """
    if not path.is_absolute() or '..' in path.parts:
        raise OSError('Not an absolute local path')
    if os.name == 'nt' and (not re.fullmatch(r'[A-Za-z]:', path.drive)
                            or ct.windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3, 6)):
        raise OSError('Not a local disk')
    info = None
    try:
        for entry in (*reversed(path.parents), path):
            info = entry.lstat()
            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & (0x400 | 0x1000 | 0x40000 | 0x400000):
                raise OSError('Linked or offline path')
        return info
    except (FileNotFoundError, NotADirectoryError):
        return None


def passive_saved_settings(data):
    """Allowlisted defaults only; never replay WAL, initialize DB, or open story rows."""
    path = data / 'nexus.db'
    try:
        info = local_path_info(path)
        if info is None:
            return {}
        if not stat.S_ISREG(info.st_mode):
            return None
        def active_journal():
            return any(local_path_info(path.with_name(path.name + suffix)) is not None
                       for suffix in ('-wal', '-journal', '-shm'))
        if active_journal():
            return None
        result = {}
        with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro&immutable=1', uri=True, timeout=.2)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            deadline = time.monotonic() + .5
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 500)
            kind = db.execute("SELECT type FROM sqlite_master WHERE name='app_settings'").fetchone()
            if kind != ('table',):
                return None
            for key in ('default_model', 'comfy_dir', 'comfy_url'):
                row = db.execute('SELECT substr(value,1,4097) FROM app_settings WHERE key=? LIMIT 1', (key,)).fetchone()
                if row and row[0] is not None:
                    value = json.loads(row[0])
                    if value is not None and not isinstance(value, str):
                        return None
                    if value:
                        result[key] = value
        return None if active_journal() else result
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return None


PASSIVE_ERRORS = (OSError, ValueError, RuntimeError, http.client.HTTPException)


def passive_launcher_config(data):
    """Distinguish absent (automatic defaults) from invalid or unsafe settings."""
    path = data / 'launcher.json'
    info = local_path_info(path)
    if info is None:
        return {}
    if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
        raise ValueError('Launcher settings cannot be inspected safely.')
    with path.open('rb') as src:
        config = json.loads(src.read(65537))
    if not isinstance(config, dict):
        raise ValueError('Launcher settings are not an object.')
    return config


def passive_ollama(config, active_port=None):
    """GET-only, no proxies or redirects. Never fall back from a saved source."""
    import windows_provision as wp
    selected = config.get('ollama_address')
    if active_port:
        ports = (active_port,)
    elif selected:
        port = loopback_ollama_port(selected)
        if port is None:
            return None, None, ComponentStatus('Unknown', 'The saved Ollama address is not a supported local HTTP origin.')
        ports = (port,)
    elif config.get('model_dir'):
        return None, None, ComponentStatus('Not started', 'A managed model folder is selected. Unrelated Ollama servers were not checked.')
    else:
        configured = loopback_ollama_port(wp.ollama_setting('OLLAMA_HOST'))
        ports = tuple(dict.fromkeys((configured or 11434, 11434)))
    for port in ports:
        location = f'http://{LOOP}:{port}'
        try:
            version = call(port, '/api/version', timeout=.75)
            if not isinstance(version, dict) or not isinstance(version.get('version'), str) or not version['version'].strip():
                continue
        except PASSIVE_ERRORS:
            continue
        release = version['version'][:32] if re.fullmatch(r'[\w.+-]{1,32}', version['version']) else 'version not shown'
        status = ComponentStatus('Responding', f'Ollama {release} answered its version check. This check did not load a model.', location)
        try:
            tags = call(port, '/api/tags', timeout=.75)
            rows = tags.get('models') if isinstance(tags, dict) else None
            if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                return port, rows, status
        except PASSIVE_ERRORS:
            pass
        return port, None, status._replace(detail=status.detail + ' Its model list could not be checked.')
    return None, None, ComponentStatus('Offline', 'No Ollama version response. A stopped server may still be installed.',
                                       ', '.join(f'http://{LOOP}:{p}' for p in ports))


def _display_metadata(value, limit=200):
    return ''.join(char for char in value[:limit] if char.isprintable())


def narrator_component_status(rows, default, location):
    if rows is None:
        return ComponentStatus('Unknown', 'No model inventory. Start the selected Ollama yourself or open Models for local import.', location)
    names = set(local_models({'models': rows}))
    if default:
        exact = default if ':' in default.rsplit('/', 1)[-1] else default + ':latest'
        names_matching = [name for name in names if name.casefold() == exact.casefold()]
    else:
        names_matching = []
    detail = f'Saved/next default: {_display_metadata(default)}. ' if default else 'Default not set or could not be read. '
    if (default and not names_matching) or not names:
        return ComponentStatus('Not listed', detail + 'No matching local tag was listed. This does not prove that model files are missing.', location)
    name = names_matching[0] if names_matching else next(iter(names)) if len(names) == 1 else None
    size = next((row.get('size') for row in rows if row.get('name') == name), None) if name else None
    listed = ', '.join(_display_metadata(name, 110) for name in sorted(names)[:3])
    detail += f'{len(names)} local tag(s): {listed}{", …" if len(names) > 3 else ""}. Files, compatibility and story overrides not verified.'
    return ComponentStatus('Listed', detail, location, size if type(size) is int and size > 0 else None)


def semantic_component_status(folder):
    """Full pinned file checks on the worker, without importing ONNX or its native DLLs."""
    from app import semantic_recall
    size = sum(pin[1] for pin in semantic_recall.MODEL_FILES.values())
    for name, (_, expected, _) in semantic_recall.MODEL_FILES.items():
        info = local_path_info(folder / name)
        if info is None:
            return ComponentStatus('Incomplete' if local_path_info(folder) else 'Missing',
                                   f'Missing {name}. Text search works without semantic files.', str(folder), size)
        if not stat.S_ISREG(info.st_mode) or info.st_size != expected:
            return ComponentStatus('Incomplete', f'{name} does not match the pinned size. Text search still works.', str(folder), size)
    if semantic_recall.inspect_model(folder)['status'] != 'available':
        return ComponentStatus('Incomplete', 'The pinned checksum did not match. Text search still works.', str(folder), size)
    missing = [package for package in ('onnxruntime', 'tokenizers') if find_spec(package) is None]
    note = f' CPU packages not found: {", ".join(missing)}.' if missing else ''
    return ComponentStatus('Verified files', 'Pinned files verified; CPU dependencies not loaded or tested.' + note, str(folder), size)


def image_component_status(folder, address):
    import comfy_setup
    port = loopback_ollama_port(address, default=80) if isinstance(address, str) and address.lower().startswith('http://') else None
    if port is None:
        service = 'Service not probed (address unknown or not a supported loopback HTTP origin).'
        responding = False
    else:
        try:
            result = call(port, '/system_stats', timeout=.75)
            responding = isinstance(result, dict) and isinstance(result.get('system'), dict) and isinstance(result.get('devices'), list)
        except PASSIVE_ERRORS:
            responding = False
        service = f'ComfyUI {"responding" if responding else "not responding to the status check"} at {LOOP}:{port}.'
    expected = sum(size for _, _, _, size, _ in comfy_setup.MODELS)
    if folder is None:
        return ComponentStatus('Responding' if responding else 'Unknown',
                               f'{service} No explicit portable folder to inspect. Choose one in Images.', size=expected)
    if local_path_info(folder) is None:
        return ComponentStatus('Missing', f'The selected portable folder was not found. {service}', str(folder), expected)
    checks = [('portable Python', folder / 'python_embeded/python.exe', None),
              ('ComfyUI entry point', folder / 'ComfyUI/main.py', None),
              ('GGUF node', folder / 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py', None)]
    checks += [(name, folder / 'ComfyUI/models' / sub / name, size) for sub, name, _, size, _ in comfy_setup.MODELS]
    missing = []
    for label, path, size in checks:
        info = local_path_info(path)
        if info is None or not stat.S_ISREG(info.st_mode) or (size is not None and info.st_size != size):
            missing.append(label)
    if missing:
        return ComponentStatus('Incomplete', f'Missing or wrong size: {", ".join(missing)}. {service}', str(folder), expected)
    return ComponentStatus('Files found', f'{service} Portable files and model sizes match; no render, hash or node load tested.', str(folder), expected)


COMPONENTS = {
    'app': 'NEXUS application', 'webview': 'WebView2', 'runtime': 'Ollama runtime', 'narrator': 'Narrator',
    'semantic': 'Semantic memory (optional)', 'images': 'Images (optional)', 'voice': 'Voice (optional)',
}


def component_diagnostics(statuses, operations):
    lines = ['NEXUS Launcher — local status summary', 'Read-only checks, not an inference or rendering test.']
    for key, title in COMPONENTS.items():
        row = statuses.get(key, ComponentStatus('Not checked', ''))
        op, _ = operations.get(key, ('', ''))
        summary = f'{title}: {row.state}' + (f' · {row.size} bytes (payload estimate or reported size)' if row.size is not None else '')
        lines.append(summary + (f' · Most recent setup: {op}' if op else ''))
    return '\n'.join(lines)


def recover_voice_pack(assets, data, progress, cancel, *, local_dir=None):
    """The launcher must not ask the asset installer to replace a present invalid model."""
    root = assets.model_root(data)
    if local_path_info(root) is not None and not assets.ready(data):
        raise assets.VoiceAssetError(f'Refusing to replace the unverified Kokoro folder: {root}. '
                                     'Keep a backup outside the voice directory before retrying with pinned files.')
    assets.install_pack(data, progress, cancel, local_dir=local_dir)


def component_snapshot(data, hardware, *, active_port=None, owned_store=None):
    """Metadata and asset verification only. No provider lifecycle or installer calls."""
    from app import semantic_recall, voice_assets
    import windows_provision as wp

    def safe(check):
        try:
            return check()
        except PASSIVE_ERRORS:
            return ComponentStatus('Unknown', 'Could not inspect this location or metadata safely. Recheck after reviewing its setup.')

    # Invalid or unavailable settings are not treated as permission to guess another origin.
    try:
        config = passive_launcher_config(data)
    except PASSIVE_ERRORS:
        config = None
    config_ok = config is not None
    config = config or {}
    saved = passive_saved_settings(data)
    app, webview = app_component_status()
    if config_ok:
        port, rows, runtime = passive_ollama(config, active_port)
    else:
        port, rows, runtime = None, None, ComponentStatus('Unknown', 'Launcher settings could not be read; Ollama was not checked.')
    arch = (hardware or {}).get('arch')
    if config_ok and not config.get('ollama_address') and not port:
        def disk_runtime():
            release = wp._manifest()['ollama']
            asset = release['windows'].get(arch)
            installed = system_ollama_exe()
            if installed:
                return ComponentStatus('Installed', 'System executable found; server not responding or not checked.', str(installed))
            if asset is None:
                return runtime
            mode = 'nvidia' if arch == 'amd64' and hardware.get('nvidia_cuda') else (
                'vulkan' if arch == 'amd64' and hardware.get('amd_vulkan') else 'cpu')
            target = data / 'providers/ollama' / f'{release["tag"]}-{arch}-{mode}'
            common = data / 'providers/downloads'
            cache = common / f'ollama-{release["tag"]}-{arch}-{asset["sha256"]}.zip.part'
            cached = wp._cached_size(cache) if local_path_info(cache) is not None else None
            size = asset['bytes']
            if local_path_info(target) is not None:
                executable, receipt = local_path_info(target / 'ollama.exe'), local_path_info(target / '.nexus-provision.json')
                if all(info is not None and stat.S_ISREG(info.st_mode) for info in (executable, receipt)):
                    return ComponentStatus('Files found', 'Managed executable and receipt found. Use Verify managed runtime to check their integrity.', str(target), size)
                return ComponentStatus('Incomplete', 'Managed runtime files or receipt are missing. Existing files have not been changed.', str(target), size)
            note = (f'Cached ZIP: {cached:,} bytes, not verified. ' if cached else '')
            required = wp._payload_bytes(asset, mode) / 1e9
            return ComponentStatus('Incomplete' if cached else 'Missing', note +
                                   f'Managed runtime not detected. Expanded payload: about {required:.2f} GB; '
                                   'additional staging space may be needed. Reuse existing Ollama or install from the pinned local ZIP.', str(target), size)
        runtime = safe(disk_runtime)

    pending = config.get('default_model')
    default = pending.get('model') if isinstance(pending, dict) else None
    if not isinstance(default, str) or not default:
        default = (saved or {}).get('default_model', '')
    model_dir = config.get('model_dir') or wp.ollama_setting('OLLAMA_MODELS')
    source = (f'{LOOP}:{port} · Active store: {owned_store}' if port and owned_store else
              f'{LOOP}:{port} · Server store not reported' if port else
              f'Managed folder setting: {model_dir}' if isinstance(model_dir, str) and model_dir else '')
    narrator = narrator_component_status(rows, default, source)
    folder = config.get('comfy_dir') or (saved or {}).get('comfy_dir')
    address = (saved.get('comfy_url') or 'http://127.0.0.1:8188') if saved is not None and config_ok else None
    images = safe(lambda: image_component_status(Path(folder) if isinstance(folder, str) and folder else None, address))
    semantic_dir = Path(os.environ['LOCALAPPDATA']) / 'NEXUSDungeon/models/semantic' / semantic_recall.MODEL_REVISION
    semantic = safe(lambda: semantic_component_status(semantic_dir))

    def voice_check():
        model, phonemizer = voice_assets.model_root(data), voice_assets.phonemizer_root(data)
        have_model = local_path_info(model) is not None
        have_espeak = local_path_info(phonemizer) is not None
        model_ok = voice_assets.ready(data)
        espeak_ok = have_espeak and voice_assets._espeak_ready(phonemizer)
        nonlocal voice_estimate
        voice_estimate = voice_assets._requirements(data, not model_ok, not espeak_ok, online=True)
        expected = voice_assets.ARCHIVE_BYTES + voice_assets.ESPEAK_MSI_BYTES
        if model_ok and espeak_ok:
            return ComponentStatus('Verified assets', 'Kokoro receipt/inventory and eSpeak files checked; CPU synthesis not tested.', str(model), expected)
        if (have_model and not model_ok) or (have_espeak and not espeak_ok):
            voice_estimate = None
            return ComponentStatus('Incomplete', 'An existing Kokoro or eSpeak folder failed its asset checks. Setup will not replace it. '
                                   'Keep a backup outside the voice directory before retrying with pinned files.', str(model.parent), expected)
        status = 'Incomplete' if have_model or have_espeak or voice_estimate[0] < expected else 'Missing'
        absent = ', '.join(name for name, ok in (('Kokoro', model_ok), ('eSpeak NG', espeak_ok)) if not ok)
        return ComponentStatus(status, f'{absent} missing or failed asset checks. Estimated download remaining: '
                               f'{voice_estimate[0] / 1e6:.0f} MB; free space needed: {voice_estimate[1] / 1e6:.0f} MB.', str(model), expected)

    voice_estimate = None
    voice = safe(voice_check)
    return dict(app=app, webview=webview, runtime=runtime, narrator=narrator, semantic=semantic,
                images=images, voice=voice), voice_estimate


def gui(data):
    import tkinter as tk
    from tkinter import ttk, messagebox
    import windows_provision as provision
    sys.path.insert(0, str(ROOT / 'backend'))
    from app import voice_assets

    with Instance(data) as lock:
        if not lock.acquired:
            lock.request_activation()
            return 0
        shutdown = data / 'stop-request'
        shutdown.unlink(missing_ok=True)
        root = tk.Tk()
        root.title('NEXUS Dungeon Launcher')
        with contextlib.suppress(tk.TclError):
            root.iconbitmap(default=str(DESKTOP.parent / 'Nexus.ico'))
        root.minsize(640, 425)
        panel = ttk.Frame(root, padding=(18, 14))
        panel.pack(fill='both', expand=True)
        ttk.Label(panel, text='NEXUS Dungeon', font=('Segoe UI', 18, 'bold')).pack(anchor='w')
        info = tk.StringVar(value='Checking this PC…')
        details = tk.StringVar(value='')
        ttk.Label(panel, textvariable=details, wraplength=570).pack(anchor='w', pady=(4, 5))
        tree = ttk.Treeview(panel, columns=('status', 'size', 'setup'), show='tree headings', height=len(COMPONENTS), selectmode='browse')
        for column, text, width in (('#0', 'Component', 205), ('status', 'Status', 135), ('size', 'Size / estimate', 115), ('setup', 'Last setup', 105)):
            tree.heading(column, text=text)
            tree.column(column, width=width, minwidth=80, anchor='e' if column == 'size' else 'w')
        statuses = {key: ComponentStatus('Not checked', 'Component checks are read-only.') for key in COMPONENTS}
        operations = {}
        for key, title in COMPONENTS.items():
            tree.insert('', 'end', iid=key, text=title, values=('Not checked', '—', '—'))
        tree.selection_set('app')
        tree.pack(fill='x', pady=(2, 4))
        component_detail = tk.StringVar(value='Select a component to see its status and recovery options.')
        ttk.Label(panel, textvariable=component_detail, wraplength=570).pack(anchor='w', pady=(0, 5))
        recovery_row = ttk.Frame(panel)
        recovery_row.pack(fill='x')
        ttk.Separator(panel).pack(fill='x', pady=8)
        ttk.Label(panel, textvariable=info, wraplength=570).pack(anchor='w', pady=(0, 5))
        bar = ttk.Progressbar(panel, maximum=100)
        bar.pack(fill='x', pady=(0, 6))
        buttons = ttk.Frame(panel)
        buttons.pack(anchor='w')
        actions = queue.Queue()
        active = None
        cancel = threading.Event()
        stopping = False
        services = None
        provider_port = None
        hardware = None
        rec = None
        voice_estimate = None
        current_op = None
        recheck_requested = False
        choices = []
        selected = tk.StringVar()
        model_picker = ttk.Combobox(panel, textvariable=selected, state='disabled', width=55)
        model_picker.pack(anchor='w', pady=(0, 8), before=buttons)
        profile_labels = {spec[0]: key for key, spec in provision.HARDWARE_PROFILES.items()}
        profile_row = ttk.Frame(panel)
        profile_row.pack(anchor='w', pady=(0, 6), before=model_picker)
        ttk.Label(profile_row, text='Hardware profile').pack(side='left', padx=(0, 8))
        profile_id = read_launcher(data).get('hardware_profile')
        profile_choice = tk.StringVar(value=next((label for label, key in profile_labels.items() if key == profile_id), 'Automatic'))
        profile_picker = ttk.Combobox(profile_row, textvariable=profile_choice,
                                      values=('Automatic', *profile_labels), state='disabled', width=30)
        profile_picker.pack(side='left')

        def progress(label, amount=None):
            actions.put(('progress', (label, amount)))

        def worker(fn):
            try:
                result = fn()
                actions.put(('success', result if isinstance(result, str) else None))
            except Exception as error:
                actions.put(('error', str(error)))

        def run(fn, *, cancellable=True, component=None):
            nonlocal active, current_op
            if active is not None or stopping:
                return
            cancel.clear()
            current_op = component
            if component:
                operations[component] = ('Working', 'Setup in progress.')
            start.configure(state='disabled')
            model_picker.configure(state='disabled')
            profile_picker.configure(state='disabled')
            voice.configure(state='disabled')
            manual_ollama.configure(state='disabled')
            manual_voice.configure(state='disabled')
            verify_ollama.configure(state='disabled')
            cancel_setup.configure(state='normal' if cancellable else 'disabled')
            bar.configure(mode='indeterminate', value=0)
            bar.start(15)
            active = threading.Thread(target=worker, args=(fn,), daemon=False)
            render_dashboard()
            active.start()

        def scan_components():
            checks, estimate = component_snapshot(data, hardware, active_port=provider_port,
                                                   owned_store=getattr(services, 'ollama_store', None))
            actions.put(('components', (checks, estimate)))

        def detect():
            nonlocal hardware
            try:
                hardware = provision.hardware(data)
            except (OSError, provision.ProvisionUnavailable):
                hardware = {}
            actions.put(('hardware', None))
            scan_components()

        def play():
            nonlocal services, provider_port
            if services:
                services.close()
            provider_port = None
            services = Services(data)

            def got_port(port):
                nonlocal provider_port
                provider_port = port

            if launch_session(data, services, rec, progress, cancel,
                              stage=lambda name: actions.put(('stage', name)), on_port=got_port):
                actions.put(('open', None))

        def on_play():
            nonlocal rec
            if statuses['app'].state != 'Installed' or statuses['webview'].state != 'Ready':
                info.set('Review the application and WebView2 statuses before Play.')
                return
            if not services or not hasattr(services, 'url'):
                picked = next((item for item in choices if item['label'] == selected.get()), None)
                if picked is not None:
                    rec = picked
                size = f'{rec["bytes"] / (1 << 30):.1f} GiB' if rec else 'the local model files'
                runtime_size = statuses['runtime'].size
                archive = f' (pinned ZIP: {runtime_size / 1e9:.2f} GB)' if runtime_size else ''
                if messagebox.askokcancel('Start NEXUS', 'NEXUS will reuse a local narrator if available. '
                        f'Otherwise setup may download Ollama{archive} and the selected model (up to {size}). Continue?', parent=root):
                    run(play, component='runtime')

        start = ttk.Button(buttons, text='Play', command=on_play, state='disabled')
        start.pack(side='left', padx=(0, 8))
        voice_installed = False

        def download_voice():
            if voice_estimate is None:
                info.set('Voice download size is unknown. Recheck components or use the local voice files.')
                return
            download_bytes, free_bytes = voice_estimate
            download_mb, free_mb = (math.ceil(size / 1_000_000) for size in (download_bytes, free_bytes))
            if not messagebox.askokcancel('Install Elder Storyteller',
                    f'Estimated remaining download: {download_mb} MB. Estimated free space needed: {free_mb} MB. '
                    'Setup reuses verified components and resumes saved downloads when the host supports it. '
                    'A host that does not support resume can require the full archive. '
                    'After setup, the voice runs offline on the CPU. No story text is sent online.', parent=root):
                return

            def install():
                recover_voice_pack(voice_assets, data, progress, cancel)

            run(install, component='voice')

        voice = ttk.Button(buttons, text='Install voice pack', command=download_voice, state='disabled')
        voice.pack(side='left')

        def provider():
            """Local Ollama port for model management (reuses a running NEXUS session)."""
            nonlocal services, provider_port
            if services is not None and provider_port:
                return provider_port
            services = services or Services(data)
            provider_port = services.use_ollama(cancel, progress, provision.provision_ollama,
                                                allow_provision=False, require_models=False)
            return provider_port

        def open_models():
            from app.defaults import ORION_ALIAS, ORION_SOURCE
            from tkinter import filedialog, simpledialog

            if active is not None:
                info.set('Wait for the current setup operation to finish before opening Models.')
                return
            window = tk.Toplevel(root)
            window.title('Narrator models')
            window.transient(root)
            window.grab_set()
            frame = ttk.Frame(window, padding=14)
            frame.pack(fill='both', expand=True)
            store = tk.StringVar(value='')
            ttk.Label(frame, text='Narrator models', font=('Segoe UI', 13, 'bold')).pack(anchor='w')
            ttk.Label(frame, textvariable=store, wraplength=560).pack(anchor='w', pady=(4, 8))
            tree = ttk.Treeview(frame, columns=('size', 'status'), show='tree headings', height=8, selectmode='browse')
            tree.heading('#0', text='Model')
            tree.heading('size', text='Size')
            tree.heading('status', text='Status')
            tree.column('#0', width=340)
            tree.column('size', width=80, anchor='e')
            tree.column('status', width=150)
            tree.pack(fill='both', expand=True)
            note = tk.StringVar(value='Checking the local model service without starting it…')
            ttk.Label(frame, textvariable=note, wraplength=560).pack(anchor='w', pady=(8, 6))
            row = ttk.Frame(frame)
            row.pack(anchor='w')
            local_row = ttk.Frame(frame)
            local_row.pack(anchor='w', pady=(6, 0))
            state = {'installed': {}, 'incomplete': {}, 'default': '', 'names': {}, 'real': {},
                     'port': None, 'inventory': False, 'complete': False, 'location': ''}
            work = queue.Queue()
            op_cancel = threading.Event()
            busy = False
            can_cancel = False
            controls = []

            def describe():
                store.set(state['location'])

            def refresh(select=None):
                tree.delete(*tree.get_children())
                state['names'].clear()
                listed = set()
                found = 'Files present' if state['complete'] else 'Listed; unverified'
                for item in choices:
                    have = item['model'].casefold() in state['installed']
                    incomplete = item['model'].casefold() in state['incomplete']
                    status = ('Default · ' if item['model'].casefold() == state['default'].casefold() else '') + (
                        found if have else 'Files incomplete' if incomplete else 'Not listed' if state['inventory'] else 'Unknown')
                    if item.get('recommended'):
                        status += ' · Recommended'
                    name = state['real'].get(item['model'].casefold(), item['model'])
                    label = narrator_label(name) if name.casefold() in (ORION_SOURCE.casefold(), provision.MEROMERO['model'].casefold()) else item['label']
                    iid = tree.insert('', 'end', text=label, values=(f'{item["bytes"] / 1e9:.1f} GB', status))
                    state['names'][iid] = name
                    listed.add(item['model'].casefold())
                for name, size in sorted(state['installed'].items()):
                    if name in listed:
                        continue
                    status = ('Default · ' if name == state['default'].casefold() else '') + found
                    exact = state['real'][name]
                    iid = tree.insert('', 'end', text=narrator_label(exact), values=(f'{size / 1e9:.1f} GB', status))
                    state['names'][iid] = exact
                for name, model in sorted(state['incomplete'].items()):
                    if name not in listed:
                        iid = tree.insert('', 'end', text=narrator_label(model), values=('—', 'Files incomplete'))
                        state['names'][iid] = model
                for iid, name in state['names'].items():
                    if name == select:
                        tree.selection_set(iid)
                        tree.focus(iid)
                        tree.see(iid)
                        break
                describe()

            def load():
                config = passive_launcher_config(data)
                port, inventory, status = passive_ollama(config, provider_port)
                rows = inventory or []
                advertised = local_models({'models': rows})
                owned_store = getattr(services, 'ollama_store', None)
                names = set(provision.present_store_models(owned_store, advertised) if owned_store is not None else advertised)
                pending = config.get('default_model')
                current = (passive_saved_settings(data) or {}).get('default_model', '')
                if services is not None and getattr(services, 'api', None):
                    current = call(services.api, '/api/settings').get('default_model') or ''
                chosen_folder = config.get('model_dir')
                if port:
                    location = f'{status.location} · Active store: {owned_store}' if owned_store else f'{status.location} · Server store not reported'
                else:
                    location = status.detail + (f' Managed folder: {chosen_folder}' if isinstance(chosen_folder, str) else '')
                return {'incomplete': {name.casefold(): name for name in advertised if name not in names},
                        'installed': {r['name'].casefold(): r.get('size', 0) for r in rows if r.get('name') in names},
                        'real': {r['name'].casefold(): r['name'] for r in rows if r.get('name') in names},
                        'default': pending['model'] if isinstance(pending, dict) and isinstance(pending.get('model'), str) else current,
                        'port': port, 'inventory': inventory is not None, 'complete': owned_store is not None, 'location': location}

            def background(fn, done_text, *, rescan=True, select=None, finished=None, cancellable=False):
                nonlocal busy, can_cancel
                if busy:
                    return
                busy = True
                can_cancel = cancellable
                op_cancel.clear()
                action_states()
                def task():
                    try:
                        result = fn()
                        rows = load() if rescan else None
                        work.put(('done', (result, rows, done_text, select, finished)))
                    except Exception as error:
                        work.put(('error', str(error)))
                threading.Thread(target=task, daemon=True).start()

            def drain_work():
                nonlocal busy
                while True:
                    try:
                        kind, value = work.get_nowait()
                    except queue.Empty:
                        break
                    if kind == 'progress':
                        label, amount = value
                        if not op_cancel.is_set():
                            note.set(label + (f' — {amount:.0%}' if amount is not None else ''))
                        continue
                    busy = False
                    if kind == 'done':
                        result, rows, text, select, finished = value
                        if rows is not None:
                            state.update(rows)
                            refresh(select or chosen())
                        note.set(text + (' Ollama was not started; use an existing server or Import GGUF to add a local model.'
                                         if rows is not None and not state['inventory'] else ''))
                        if finished:
                            finished(result)
                    else:
                        note.set(f'Could not finish: {value}')
                    action_states()
                window.after(60, drain_work)

            def chosen():
                picked = tree.selection()
                return state['names'].get(picked[0]) if picked else None

            def download():
                name = chosen()
                if not name:
                    return
                if name.casefold() in state['installed']:
                    note.set('Already listed by Ollama; nothing will be downloaded.')
                    return
                item = next((i for i in choices if i['model'].casefold() == name.casefold()), None)
                if not item:
                    note.set('This model is not in the download catalog. Use a complete model or import its local GGUF.')
                    return
                if not messagebox.askokcancel('Download narrator', f'Download {name} (about {item["bytes"] / 1e9:.1f} GB) '
                                              'into the model folder? You can keep using NEXUS meanwhile.', parent=window):
                    return

                def pull():
                    port = provider()
                    provision.pull_model(f'http://{LOOP}:{port}', name, tell, op_cancel)
                background(pull, f'Downloaded {name}.', cancellable=True)

            def tell(label, amount=None):
                work.put(('progress', (label, amount)))

            def import_gguf():
                filename = filedialog.askopenfilename(parent=window, title='Choose a local narrator GGUF',
                                                       filetypes=(('GGUF model', '*.gguf'),))
                if not filename:
                    return
                name = simpledialog.askstring('Name the imported narrator',
                    'Enter a new lowercase model name, such as my-narrator. Existing names are rejected.', parent=window)
                if name is None:
                    return
                try:
                    alias = _manual_narrator_alias(name)
                except ValueError as error:
                    note.set(str(error))
                    return
                if not messagebox.askokcancel('Import GGUF', f'Import {Path(filename).name} as {alias} in the active local Ollama?\n\n'
                        'Ollama will copy the weights into its model folder only if it does not already have the same file. '
                        'The original stays where it is. This may start an installed local Ollama server, but does not '
                        'download or run a model or change story settings.', parent=window):
                    return
                note.set('Validating the local GGUF…')
                def install():
                    port = provider()
                    return import_gguf_narrator(port, filename, alias, tell, op_cancel, store=getattr(services, 'ollama_store', None))
                background(install, f'Imported and verified {alias}. Select Use for new adventures to make it the default.',
                           select=alias, cancellable=True)

            def configure_orion():
                name = chosen()
                if not name or name.casefold() != ORION_SOURCE.casefold() or name.casefold() not in state['installed']:
                    return
                if not messagebox.askokcancel('Configure Orion 26B', f'Create {ORION_ALIAS} in the active local Ollama?\n\n'
                        'This is the NEXUS text-only configuration for the same Orion weights, not a fine-tune. '
                        'It leaves the source model and all story settings unchanged. Nothing is downloaded.', parent=window):
                    return
                note.set('Checking the local Orion weights…')
                background(lambda: configure_orion_narrator(provider(), name, op_cancel),
                           f'Configured {ORION_ALIAS}. Select Use for new adventures to make it the default.',
                           select=ORION_ALIAS, cancellable=True)

            def model_details():
                name = chosen()
                if not name:
                    return
                def show(result):
                    cap = ', '.join(result['capabilities']) or 'Not reported'
                    special_tokens = ', '.join(f'{k}={v}' for k, v in result['special_tokens'].items()) or 'Not reported'
                    description = ('Reserved NEXUS Orion identifier. The NEXUS alias recipe reuses weights; it is not a fine-tune.\n\n'
                                   if name.casefold() == ORION_ALIAS else '')
                    messagebox.showinfo('Advanced model details',
                        f'{description}Identifier: {name}\nArchitecture: {result["architecture"] or "Not reported"}'
                        f'\nQuantization: {result["quantization"] or "Not reported"}\nCapabilities: {cap}'
                        f'\nTrained context: {result["trained_context"] or "Not reported"} (not the saved story context)'
                        f'\nWeight layer: {result["weight_digest"] or "Not reported"}'
                        f'\nRenderer: {result["renderer"] or "Not reported"}'
                        f'\nTemplate source: {result["template_source"] or "Not reported"}'
                        f'\nTemplate SHA-256: {result["template_sha256"] or "Not reported"}'
                        f'\nSpecial token IDs: {special_tokens}'
                        f'\nProvider system instruction: {"present" if result["system_instruction"] else "none reported"}'
                        f'\nProvider defaults (stories keep their overrides):\n{result["parameters"][:800] or "Not reported"}', parent=window)
                if name.casefold() not in state['installed']:
                    messagebox.showinfo('Advanced model details', f'Identifier: {name}\nThe model is not installed or its files are incomplete.', parent=window)
                    return
                port = state['port']
                background(lambda: _narrator_metadata(name, call(port, '/api/show', {'model': name}, timeout=15)),
                           'Select a model, then choose an action.', rescan=False, finished=show)

            def make_default():
                name = chosen()
                if not name:
                    return
                if name.casefold() not in state['installed']:
                    note.set('Choose a model listed by the local Ollama server.')
                    return
                keep = messagebox.askyesnocancel('Use for new adventures',
                    f'Use {name} for new adventures?\n\nYes: existing adventures keep the narrator they use now.\n'
                    'No: existing adventures that follow the default switch too.', parent=window)
                if keep is None:
                    return

                def apply():
                    if services is not None and getattr(services, 'api', None):
                        apply_default_model(services.api, name, keep)
                        if call(services.api, '/api/settings').get('default_model') != name:
                            raise RuntimeError('NEXUS could not verify the narrator setting.')
                    else:
                        pending = {'model': name, 'keep_existing': keep}
                        update_launcher(data, default_model=pending)
                        if read_launcher(data).get('default_model') != pending:
                            raise RuntimeError('NEXUS could not verify the next-launch narrator setting.')
                running = services is not None and getattr(services, 'api', None)
                background(apply, f'{name} is the narrator for new adventures.' if running else
                           f'{name} is selected for the next Play.', select=name)

            def remove():
                name = chosen()
                if not name or name.casefold() not in state['installed']:
                    return
                if name.casefold() == state['default'].casefold():
                    note.set('Choose a different default narrator before removing this one.')
                    return
                if not messagebox.askyesno('Remove model', f'Permanently delete {name} from the model folder? '
                                           'Adventures that use it will need another narrator.', parent=window, icon='warning'):
                    return
                port = state['port']
                background(lambda: provision.delete_model(f'http://{LOOP}:{port}', name), f'Removed {name}.')

            def use_source(message, **settings):
                nonlocal services, provider_port
                update_launcher(data, **settings)
                if services is not None and getattr(services, 'api', None):
                    note.set(message + ' Takes effect next launch; the running server is unchanged.')
                    return
                if services:
                    services.close()
                services, provider_port = None, None
                state.update(installed={}, incomplete={}, default='', real={}, port=None, inventory=False, complete=False, location='')
                refresh()
                note.set('Checking the selected local model service without starting it…')
                background(lambda: None, message)

            def choose_folder():
                folder = filedialog.askdirectory(parent=window, title='Choose where NEXUS keeps narrator models',
                                                 initialdir=str(provision.default_model_dir(data)), mustexist=False)
                if folder:
                    use_source('Model folder selected. Existing files were not moved.', model_dir=folder, ollama_address=None)

            def reset_folder():
                use_source('Using automatic detection.', model_dir=None, ollama_address=None)

            def choose_server():
                address = simpledialog.askstring('Use existing Ollama',
                    'Enter your local Ollama address. Leave it empty for automatic detection.', parent=window,
                    initialvalue=read_launcher(data).get('ollama_address') or f'http://{LOOP}:11434')
                if address is None:
                    return
                address = address.strip()
                port = loopback_ollama_port(address)
                if address and port is None:
                    note.set('Use localhost or 127.0.0.1 with the server port. Remote addresses are not supported here.')
                    return
                use_source('Local Ollama source selected.', ollama_address=f'http://{LOOP}:{port}' if address else None, model_dir=None)

            def close_models():
                if busy:
                    note.set('Wait for the current model operation to finish, or select Cancel if available.')
                    return
                window.destroy()
                actions.put(('recheck', None))

            def cancel_operation():
                op_cancel.set()
                note.set('Cancelling where possible. Any request already accepted by Ollama may finish; check the model list.')
                action_states()

            def button(parent, text, command):
                control = ttk.Button(parent, text=text, command=command)
                control.pack(side='left', padx=(0, 6))
                controls.append(control)
                return control

            def action_states(*_):
                for control in controls:
                    control.state(['disabled'] if busy else ['!disabled'])
                name = (chosen() or '').casefold()
                if not busy:
                    if not name:
                        details_button.state(['disabled'])
                    if name not in state['installed']:
                        default_button.state(['disabled'])
                        remove_button.state(['disabled'])
                    if name != ORION_SOURCE.casefold() or name not in state['installed'] or ORION_ALIAS in state['installed']:
                        configure_button.state(['disabled'])
                    if not any(i['model'].casefold() == name for i in choices) or name in state['installed']:
                        download_button.state(['disabled'])
                cancel_button.state(['!disabled'] if busy and can_cancel and not op_cancel.is_set() else ['disabled'])

            download_button = button(row, 'Download', download)
            default_button = button(row, 'Use for new adventures', make_default)
            remove_button = button(row, 'Remove…', remove)
            details_button = button(row, 'Details…', model_details)
            button(row, 'Refresh', lambda: background(lambda: None, 'Select a model, then choose an action.'))
            button(local_row, 'Import GGUF…', import_gguf)
            configure_button = button(local_row, 'Configure Orion…', configure_orion)
            button(local_row, 'Use existing Ollama…', choose_server)
            folder_row = ttk.Frame(frame)
            folder_row.pack(anchor='w', pady=(6, 0))
            button(folder_row, 'Model folder…', choose_folder)
            button(folder_row, 'Default folder', reset_folder)
            button(folder_row, 'Close', close_models)
            cancel_button = ttk.Button(folder_row, text='Cancel operation', command=cancel_operation)
            cancel_button.pack(side='left')
            window.protocol('WM_DELETE_WINDOW', close_models)
            window.bind('<Destroy>', lambda event: op_cancel.set() if event.widget is window else None)
            tree.bind('<<TreeviewSelect>>', action_states)
            window.after(60, drain_work)
            background(lambda: None, 'Select a model, then choose an action.')

        ttk.Button(buttons, text='Models…', command=open_models).pack(side='left', padx=(8, 0))

        def open_images():
            import comfy_setup
            if active is not None:
                return
            window = tk.Toplevel(root)
            window.title('Illustrations (ComfyUI)')
            window.transient(root)
            frame = ttk.Frame(window, padding=14)
            frame.pack(fill='both', expand=True)
            ttk.Label(frame, text='Illustrations (optional)', font=('Segoe UI', 13, 'bold')).pack(anchor='w')
            ttk.Label(frame, wraplength=560, text='NEXUS draws scenes and portraits with a local ComfyUI and the Qwen-Image 2.1 '
                      'models. Reuse an existing ComfyUI, download missing files, or install them offline.').pack(anchor='w', pady=(4, 8))
            listing = tk.Listbox(frame, height=5, width=80)
            listing.pack(fill='x')
            note = tk.StringVar(value='Looking for existing ComfyUI folders…')
            ttk.Label(frame, textvariable=note, wraplength=560).pack(anchor='w', pady=(8, 6))
            bar_images = ttk.Progressbar(frame, maximum=100)
            bar_images.pack(fill='x', pady=(0, 8))
            row = ttk.Frame(frame)
            row.pack(anchor='w')
            found = []
            busy = {'on': False}

            def say(label, amount=None):
                def apply():
                    note.set(label)
                    if amount is not None:
                        bar_images.configure(value=max(0, min(100, 100 * amount)))
                window.after(0, apply)

            def scan(*, announce=True):
                extra = [read_launcher(data).get('comfy_dir') or '']
                if services is not None and getattr(services, 'api', None):
                    with contextlib.suppress(Exception):
                        extra.append(call(services.api, '/api/settings').get('comfy_dir') or '')
                rows = comfy_setup.detect(extra)
                def show():
                    found[:] = rows
                    listing.delete(0, 'end')
                    for r in rows:
                        state = 'ready' if r['ready'] else ('needs models' if r['portable'] else 'incomplete')
                        listing.insert('end', f'{r["folder"]} — {state}{"" if r["gguf_node"] else ", needs GGUF node"}')
                    if announce:
                        note.set('Select a folder to use, or install ComfyUI.' if rows else 'No existing ComfyUI found. Install it here.')
                window.after(0, show)

            def background(fn):
                if busy['on']:
                    return
                busy['on'] = True
                def task():
                    try:
                        fn()
                    except Exception as error:  # shown to the user; partial downloads resume next time
                        say(f'Could not finish: {error}')
                    finally:
                        busy['on'] = False
                        scan(announce=False)
                threading.Thread(target=task, daemon=True).start()

            def set_folder(folder):
                if services is not None and getattr(services, 'api', None):
                    call(services.api, '/api/settings', {'comfy_dir': str(folder)}, method='PUT')
                else:
                    update_launcher(data, comfy_dir=str(folder))

            def use_selected():
                picked = listing.curselection()
                if not picked:
                    return
                row_ = found[picked[0]]
                set_folder(row_['folder'])
                say(f'NEXUS will use {row_["folder"]} for illustrations.' +
                    ('' if row_['ready'] else ' Some files are missing; choose Install / complete to add them.'))

            def choose_image_target():
                from tkinter import filedialog
                picked = listing.curselection()
                start_dir = found[picked[0]]['folder'] if picked else str(Path.home())
                folder = filedialog.askdirectory(parent=window, initialdir=start_dir, mustexist=False,
                                                 title='Choose the ComfyUI destination (existing portable or empty folder)')
                if not folder:
                    return None
                target = Path(folder)
                if not comfy_setup.inspect(target)['portable'] and target.exists() and any(target.iterdir()):
                    target = target / 'ComfyUI_windows_portable'
                return target

            def install():
                if busy['on']:
                    return
                gpu = comfy_setup.describe_gpu(hardware or {})
                if gpu is None:
                    messagebox.showinfo('Illustrations', 'Automatic setup needs an NVIDIA or AMD GPU. You can still point NEXUS '
                                        'at a ComfyUI installed another way.', parent=window)
                    return
                target = choose_image_target()
                if target is None:
                    return
                need, free = comfy_setup.required_bytes(target, gpu)
                amd = '\n\nAMD GPUs use the official ComfyUI AMD (ROCm) build. NEXUS has not been tested on AMD hardware yet.' if gpu == 'amd' else ''
                if not messagebox.askokcancel('Install ComfyUI', f'Install into {target}?\n\nDownloads: about {need / 1e9:.1f} GB '
                                              f'(keep {free / 1e9:.0f} GB free). Downloads are checked and resume if interrupted.{amd}',
                                              parent=window):
                    return

                def work():
                    comfy_setup.install(target, gpu, data / 'downloads' / 'comfyui', say, cancel)
                    set_folder(target)
                    say('ComfyUI is installed. Start NEXUS, then choose Test image to generate a real picture.', 1.0)
                background(work)

            def install_local():
                from tkinter import filedialog
                if busy['on']:
                    return
                target = choose_image_target()
                if target is None:
                    return
                portable = comfy_setup.inspect(target)['portable']
                gpu = None if portable else comfy_setup.describe_gpu(hardware or {})
                if not portable and gpu is None:
                    note.set('A fresh portable install needs a detected NVIDIA or AMD GPU. You can complete an existing portable install offline.')
                    return
                candidates = '\n'.join(comfy_setup.offline_filenames(gpu))
                if not messagebox.askokcancel('Install ComfyUI from files',
                        f'Complete {target} with a separate folder containing pinned files. Only missing components are installed; '
                        f'setup never downloads or renders an image.\n\nPossible files:\n{candidates}', parent=window):
                    return
                source = filedialog.askdirectory(parent=window, title='Choose the folder containing the offline ComfyUI files')
                if not source:
                    return
                source = Path(source)

                def work():
                    comfy_setup.install(target, gpu, data / 'downloads' / 'comfyui', say, cancel, local_dir=source)
                    set_folder(target)
                    say('Verified local files installed. No download or image render was started.', 1.0)
                background(work)

            def test():
                if services is None or not getattr(services, 'api', None):
                    note.set('Start NEXUS with Play first; the test renders through NEXUS itself.')
                    return

                def work():
                    say('Starting ComfyUI and rendering a test picture (the narrator is unloaded meanwhile)…')
                    result = call(services.api, '/api/images/test', {}, timeout=900)
                    say(result.get('message', '') + (f' ({result["seconds"]} s, saved to {result["file"]})' if result.get('ok') else ''))
                background(work)

            def close_images():
                window.destroy()
                actions.put(('recheck', None))

            window.protocol('WM_DELETE_WINDOW', close_images)
            for text, command in (('Use selected', use_selected), ('Install / complete…', install), ('Install from files…', install_local),
                                  ('Test image', test), ('Rescan', lambda: threading.Thread(target=scan, daemon=True).start()), ('Close', close_images)):
                ttk.Button(row, text=text, command=command).pack(side='left', padx=(0, 6))
            threading.Thread(target=scan, daemon=True).start()

        ttk.Button(buttons, text='Images…', command=open_images).pack(side='left', padx=(8, 0))
        def install_local_ollama():
            from tkinter import filedialog
            try:
                release = provision._manifest()['ollama']['tag']
                arch = hardware['arch'] if hardware else 'amd64'
            except (KeyError, provision.ProvisionError):
                info.set('The packaged Ollama release metadata is missing. Repair NEXUS Setup.')
                return
            if not messagebox.askokcancel('Install Ollama from ZIP',
                    f'Choose the official Ollama {release} file ollama-windows-{arch}.zip. '
                    'NEXUS verifies and installs it locally without downloading or starting anything. '
                    'Your existing models and the selected provider address are unchanged.', parent=root):
                return
            filename = filedialog.askopenfilename(parent=root, title=f'Choose the Ollama {release} ({arch}) ZIP',
                                                  filetypes=[('Ollama ZIP archive', '*.zip')])
            if filename:
                run(lambda: provision.provision_ollama(data, progress, cancel, local_archive=Path(filename)), component='runtime')

        def install_local_voice():
            from tkinter import filedialog
            if not messagebox.askokcancel('Install voice from files',
                    f'Select a folder with the official {voice_assets.MODEL_NAME}.tar.bz2 and eSpeak NG 1.52.0 espeak-ng.msi. '
                    'Only missing components are installed. This option never downloads files.', parent=root):
                return
            folder = filedialog.askdirectory(parent=root, title='Choose the folder containing the voice pack files')
            if folder:
                def install():
                    recover_voice_pack(voice_assets, data, progress, cancel, local_dir=Path(folder))
                run(install, component='voice')

        def verify_runtime():
            def check():
                provision.provision_ollama(data, progress, cancel, offline_only=True)
                return 'Managed files matched the local installation receipt. Ollama was not started.'
            run(check, component='runtime')

        def cancel_step():
            cancel_setup.configure(state='disabled')
            cancel.set()
            info.set('Cancelling setup…')

        def size_label(size):
            if size is None:
                return '—'
            return f'{size / 1e9:.2f} GB' if size >= 1e9 else f'{size / 1e6:.0f} MB' if size >= 1e6 else f'{size:,} B'

        def render_hardware(*, keep_model=True):
            nonlocal rec
            detected = hardware or {}
            manual = profile_labels.get(profile_choice.get())
            suggested = provision.recommended_profile(detected)
            choices[:] = provision.story_choices(detected, {'hardware_profile': manual}) if detected else []
            labels = [item['label'] for item in choices]
            previous = selected.get() if keep_model else ''
            selected.set(previous if previous in labels else labels[0] if labels else '')
            model_picker.configure(values=labels)
            rec = next((item for item in choices if item['label'] == selected.get()), None)
            gpu = detected.get('gpu') or (detected.get('gpu_vendor') if detected.get('amd_vulkan') else None) or 'GPU not confirmed'
            if vram := detected.get('vram_bytes'):
                gpu = f'{gpu} ({vram / provision.GIB:.1f} GiB dedicated)'
            arch = detected.get('arch', 'Unknown CPU')
            cpu = f'{arch} · {detected["cpu_logical"]} logical cores' if detected.get('cpu_logical') else arch
            if features := detected.get('cpu_features'):
                cpu += f' · {features[-1]}'
            backend = {'CUDA': 'CUDA candidate', 'Vulkan': 'Vulkan candidate (AMD untested)',
                       'CPU': 'CPU fallback'}.get(detected.get('backend_candidate', ''), 'Backend not confirmed')
            free = size_label(detected.get('disk_free_bytes'))
            ram = size_label(detected.get('ram_bytes') or None)
            available = size_label(detected.get('ram_available_bytes') if detected.get('ram_bytes') else None)
            tier = provision.HARDWARE_PROFILES[suggested][0] if suggested else 'No GPU tier confirmed'
            model = next((item for item in choices if item.get('recommended')), None)
            hint = (f'New setup: {model["label"]} · ~{size_label(model["bytes"])} weights · '
                    f'{model["context"]:,} token starting context.' if model else 'Reuse an installed narrator or open Models.')
            details.set(f'{gpu} · {backend}\n{cpu} · RAM {available} available / {ram} · Data drive {free} free\n'
                        f'Automatic suggestion: {tier}. {hint}\n'
                        'Profile guides setup only. Check actual performance on your model and GPU.')

        def change_profile(_event):
            if active is not None or stopping:
                return
            prior = read_launcher(data).get('hardware_profile')
            choice = profile_labels.get(profile_choice.get())
            if choice != prior:
                try:
                    update_launcher(data, hardware_profile=choice)
                except OSError:
                    profile_choice.set(next((label for label, key in profile_labels.items() if key == prior), 'Automatic'))
                    info.set('Could not save the hardware profile. Your previous selection was restored.')
                    return
            render_hardware(keep_model=False)
            idle_controls()
            info.set('Profile saved. Your installed models, story context, and optional components were not changed.')

        profile_picker.bind('<<ComboboxSelected>>', change_profile)

        def show_repair():
            messagebox.showinfo('Repair NEXUS', 'Close NEXUS and use your existing Windows NEXUS Setup to repair the application '
                'or restore the WebView2 prerequisite. Do not uninstall or remove the data directory. '
                'Then reopen the launcher and recheck components.', parent=root)

        def show_semantic():
            from app import semantic_recall
            files = '\n'.join(semantic_recall.MODEL_FILES)
            folder = statuses['semantic'].location or 'the installed semantic model directory'
            messagebox.showinfo('Optional semantic memory', 'Basic text search works without semantic memory. If you already '
                'have the pinned MiniLM assets, place the two files below in a missing or empty model directory, then recheck. '
                'The launcher does not overwrite an existing file or install CPU dependencies.\n\n'
                f'{folder}\n\n{files}', parent=root)

        recovery = {
            'app': ('Repair instructions…', show_repair), 'webview': ('Repair instructions…', show_repair),
            'runtime': ('Install / verify from ZIP…', install_local_ollama), 'narrator': ('Open Models…', open_models),
            'semantic': ('Local files instructions…', show_semantic), 'images': ('Open Images…', open_images),
            'voice': ('Install from local voice files…', install_local_voice),
        }

        def render_dashboard(*_):
            for key, row in statuses.items():
                op, _ = operations.get(key, ('', ''))
                tree.item(key, values=(row.state, size_label(row.size), op or '—'))
            key = (tree.selection() or ('app',))[0]
            row = statuses[key]
            op, note = operations.get(key, ('', ''))
            summary = f'{row.state}: {row.detail}'
            if row.location:
                summary += f'\nLocation: {_display_metadata(row.location, 280)}'
            if op:
                summary += f'\nLast setup: {op}. {_display_metadata(note, 300)}'
            component_detail.set(summary)
            label, action = recovery[key]
            component_action.configure(text=label, command=action, state='normal' if active is None and not stopping else 'disabled')
            recheck_button.configure(state='normal' if active is None and not stopping else 'disabled')

        def copy_summary():
            root.clipboard_clear()
            root.clipboard_append(component_diagnostics(statuses, operations))
            info.set('Status summary copied. Paths, model names, logs and raw errors are not included.')

        recheck_button = ttk.Button(recovery_row, text='Recheck components', command=lambda: run(detect, cancellable=False))
        recheck_button.pack(side='left')
        component_action = ttk.Button(recovery_row)
        component_action.pack(side='left', padx=8)
        ttk.Button(recovery_row, text='Copy status summary', command=copy_summary).pack(side='left')
        tree.bind('<<TreeviewSelect>>', render_dashboard)

        offline_row = ttk.Frame(panel)
        offline_row.pack(anchor='w', pady=(8, 0))
        manual_ollama = ttk.Button(offline_row, text='Install Ollama from ZIP…', command=install_local_ollama, state='disabled')
        manual_ollama.pack(side='left', padx=(0, 8))
        manual_voice = ttk.Button(offline_row, text='Install voice from files…', command=install_local_voice, state='disabled')
        manual_voice.pack(side='left', padx=(0, 8))
        verify_ollama = ttk.Button(offline_row, text='Verify managed runtime', command=verify_runtime, state='disabled')
        verify_ollama.pack(side='left', padx=(0, 8))
        cancel_setup = ttk.Button(offline_row, text='Cancel setup', command=cancel_step, state='disabled')
        cancel_setup.pack(side='left')
        def open_logs():
            logs = data / 'logs'
            if not logs.is_dir():
                info.set('No log folder exists yet. Setup and startup logs are kept here when created.')
                return
            try:
                os.startfile(logs)
            except OSError:
                info.set(f'Could not open the log folder. Find it here: {logs}')

        ttk.Button(buttons, text='Open logs', command=open_logs).pack(side='left', padx=(8, 0))
        ttk.Label(panel, text='Recheck never downloads, starts providers, or edits stories.', wraplength=570).pack(anchor='w', pady=(7, 0))

        def close():
            nonlocal stopping
            stopping = True
            cancel.set()
            info.set('Closing NEXUS and saving…')
            start.configure(state='disabled')
            model_picker.configure(state='disabled')
            profile_picker.configure(state='disabled')
            voice.configure(state='disabled')
            manual_ollama.configure(state='disabled')
            manual_voice.configure(state='disabled')
            verify_ollama.configure(state='disabled')
            cancel_setup.configure(state='disabled')
            render_dashboard()

        root.protocol('WM_DELETE_WINDOW', close)

        def idle_controls(*, retry=False):
            running = services is not None and hasattr(services, 'url')
            can_play = statuses['app'].state == 'Installed' and statuses['webview'].state == 'Ready'
            manual_ollama.configure(state='disabled' if running else 'normal')
            verify_ollama.configure(state='disabled' if running else 'normal')
            manual_voice.configure(state='disabled' if running or voice_installed else 'normal')
            cancel_setup.configure(state='disabled')
            voice.configure(state='disabled' if running or voice_installed or voice_estimate is None else 'normal',
                            text='Voice assets installed' if voice_installed else 'Install voice pack')
            start.configure(state='normal' if not running and can_play else 'disabled',
                            text='Running' if running else 'Retry Play…' if retry and can_play else 'Play')
            model_picker.configure(state='readonly' if choices and not running else 'disabled')
            profile_picker.configure(state='readonly' if not running else 'disabled')

        def update():
            nonlocal services, voice_installed, active, provider_port, voice_estimate, current_op, recheck_requested
            if shutdown.exists():
                close()
            if not stopping and lock.consume_activation():
                desktop = services.children.get('desktop') if services else None
                if desktop and desktop.poll() is None:
                    from launcher_web import restore_window
                    restore_window(desktop.pid)
                else:
                    root.deiconify()
                    root.lift()
            while True:
                try:
                    kind, payload = actions.get_nowait()
                except queue.Empty:
                    break
                if stopping:
                    continue
                if kind == 'hardware':
                    render_hardware()
                elif kind == 'components':
                    checks, voice_estimate = payload
                    statuses.update(checks)
                    voice_installed = statuses['voice'].state == 'Verified assets'
                    if not recheck_requested:
                        info.set('Select a component for recovery. Play is separate and may offer downloads.')
                    render_dashboard()
                elif kind == 'stage':
                    if current_op:
                        operations.pop(current_op, None)
                    current_op = payload
                    operations[current_op] = ('Working', 'Setup in progress.')
                    render_dashboard()
                elif kind == 'recheck':
                    recheck_requested = True
                elif kind == 'progress':
                    label, amount = payload
                    info.set(label)
                    if current_op and label.casefold().startswith(('downloading', 'resuming', 'pulling')):
                        operations[current_op] = ('Downloading', label)
                        render_dashboard()
                    elif current_op and operations[current_op][0] == 'Downloading':
                        operations[current_op] = ('Working', label)
                        render_dashboard()
                    if amount is not None:
                        bar.stop()
                        bar.configure(mode='determinate', value=max(0, min(100, 100 * amount)))
                elif kind == 'open':
                    info.set('NEXUS is running. Closing the reader stops local services.')
                    root.withdraw()
                elif kind in {'success', 'error'}:
                    active = None
                    bar.stop()
                    if current_op:
                        finished = 'Cancelled' if cancel.is_set() else 'Failed' if kind == 'error' else 'Completed'
                        operations[current_op] = (finished, payload or '')
                        recheck_requested |= current_op in {'voice', 'runtime'} and kind == 'success'
                        if finished == 'Cancelled':
                            info.set('Setup cancelled. Recheck components or choose local recovery.')
                        current_op = None
                    if kind == 'error':
                        if services and not services.children.get('desktop'):
                            services.close()
                            services = None
                            provider_port = None
                        info.set(payload)
                    idle_controls(retry=kind == 'error')
                    render_dashboard()
            if stopping and not (active and active.is_alive()):
                root.destroy()
                return
            desktop = services.children.get('desktop') if services else None
            if not stopping and desktop and desktop.poll() == 0:
                close()
            if not stopping and services and desktop and any(process.poll() is not None for process in services.children.values()):
                failures = [name for name, process in services.children.items() if process.poll() is not None]
                services.close()
                services = None
                provider_port = None
                (data / 'instance.json').unlink(missing_ok=True)
                root.deiconify()
                for name in failures:
                    operations['runtime' if name == 'ollama' else 'app'] = ('Failed', f'{name} stopped; inspect its local log.')
                info.set('A local service stopped. Recheck components or review the local logs before retrying Play.')
                idle_controls(retry=True)
                render_dashboard()
            if recheck_requested and active is None and not stopping:
                recheck_requested = False
                run(scan_components, cancellable=False)
            root.after(150, update)

        try:
            run(detect, cancellable=False)
            root.after(100, update)
            root.mainloop()
        finally:
            if services:
                services.close()
            (data / 'instance.json').unlink(missing_ok=True)
            shutdown.unlink(missing_ok=True)
    return 0


def stop_existing(data):
    with Instance(data) as lock:
        if lock.acquired:
            return 0
    (data / 'stop-request').touch()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with Instance(data) as lock:
            if lock.acquired:
                return 0
        time.sleep(.25)
    return 1


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--data-dir', type=Path)
    p.add_argument('--self-test', action='store_true')
    p.add_argument('--real-model-test', action='store_true')
    p.add_argument('--stop', action='store_true')
    p.add_argument('--setup-pc', action='store_true', help='Open the hardware setup review after startup checks.')
    p.add_argument('--classic-launcher', action='store_true', help='Use the classic Tk launcher window.')
    p.add_argument('--launcher-preview', action='store_true',
                   help='Show the launcher with passive checks only; Play, downloads and provider starts are disabled.')
    p.add_argument('--desktop-host', type=Path, help=argparse.SUPPRESS)  # development checkouts only
    p.add_argument('--serve', nargs=2, metavar=('PORT', 'STOP_FILE'), help=argparse.SUPPRESS)
    args = p.parse_args()
    if args.serve:
        return serve(int(args.serve[0]), Path(args.serve[1]))
    data = args.data_dir or default_data()
    if args.desktop_host:
        globals()['DESKTOP'] = args.desktop_host.resolve()
    if args.stop:
        return stop_existing(data)
    if args.self_test:
        installed_test(data, use_real=args.real_model_test)
        return 0
    try:
        if not args.classic_launcher:
            import launcher_web
            result = launcher_web.web_launcher(sys.modules[__name__], data, preview=args.launcher_preview,
                                               host=args.desktop_host, setup_pc=args.setup_pc)
            if result is not None:
                return result
            if args.launcher_preview:
                return 1  # Preview never falls back to a launcher that can start providers.
        return gui(data)
    except Exception as exc:
        from tkinter import messagebox
        messagebox.showerror('NEXUS Dungeon', str(exc))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
