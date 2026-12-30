"""Launcher 2.0: the NEXUS launcher UI rendered in the WebView2 host.

Python keeps every provisioning and process-management responsibility
(``installed_nexus``); this module only adds

* ``LauncherController`` — the launcher state machine (passive checks, one
  cancellable background operation at a time, Play/stop, model and component
  actions) wired to the existing functions, and
* ``LauncherServer`` — a loopback-only HTTP server (ephemeral port) serving the
  static UI from ``launcher_ui/`` and a small JSON API.

API protection: a one-time bootstrap code in the URL opened by the launcher
window is exchanged for a random per-session HttpOnly SameSite=Strict cookie.
Every request must carry that cookie and the exact ``Host``; POST additionally
requires the exact ``Origin`` and the ``X-NEXUS-Launcher: 1`` header (which
other origins cannot send without a CORS preflight this server never grants).
"""
from __future__ import annotations

import collections
import contextlib
import ctypes as ct
from ctypes import wintypes as w
import hmac
import http.client
import http.cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import queue
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse

UI_DIR = Path(__file__).resolve().with_name('launcher_ui')
STATIC = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/launcher.css': ('launcher.css', 'text/css; charset=utf-8'),
    '/launcher.js': ('launcher.js', 'text/javascript; charset=utf-8'),
    '/nexus-mark.svg': ('nexus-mark.svg', 'image/svg+xml'),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
MAX_BODY = 64 * 1024
GIB = 1 << 30
OPTIONAL = ('semantic', 'comfyui', 'illustrations', 'voice')
CARD_TITLES = {
    'app': 'Application', 'webview': 'WebView2 runtime', 'runtime': 'Ollama', 'narrator': 'Narrator models',
    'semantic': 'Semantic memory', 'comfyui': 'ComfyUI', 'illustrations': 'Illustration models', 'voice': 'Voice engine',
}
READY = {'app': {'Installed'}, 'webview': {'Ready'}, 'runtime': {'Responding', 'Installed', 'Files found'},
         'narrator': {'Listed'}, 'semantic': {'Verified files'}, 'comfyui': {'Files found', 'Responding'},
         'illustrations': {'Files found'}, 'voice': {'Verified assets'}}


def group(key):
    """Cards split from one passive status share its operations (ComfyUI + its models = images)."""
    return 'images' if key in ('comfyui', 'illustrations') else key
# Actions that could start a provider, download, change models or launch NEXUS.
PREVIEW_BLOCKED = {
    'play', 'stop_session', 'runtime_install', 'runtime_zip', 'voice_install', 'voice_local',
    'app_update', 'catalog_update', 'models_download', 'models_import', 'models_configure_orion', 'models_default', 'models_remove', 'models_context',
    'images_install', 'images_install_local', 'images_test', 'images_use', 'retry', 'recommended_install', 'recommended_gpu', 'semantic_install',
}
_BYTES = re.compile(r'\(([\d,]+) / ([\d,]+) bytes\)')
_GB = re.compile(r'([\d.]+) of ([\d.]+) GB')


class ActionError(Exception):
    def __init__(self, message, status=400, technical=''):
        super().__init__(message)
        self.status = status
        self.technical = technical


def friendly_error(exc, title=''):
    """Short user-facing text first; exact exception text kept for the details section."""
    text = str(exc).strip() or exc.__class__.__name__
    technical = ''.join(traceback.format_exception_only(type(exc), exc)).strip()
    if isinstance(exc, PermissionError):
        friendly = 'Windows denied access to a file or folder. Check the location and permissions, then retry.'
    elif isinstance(exc, (ConnectionError, socket.timeout, TimeoutError, http.client.HTTPException)):
        friendly = 'A local service did not respond. Check that it is running, then retry.'
    elif isinstance(exc, (ValueError, RuntimeError, OSError)) and len(text) <= 400:
        friendly = text  # Existing launcher/provisioning messages are written for players.
    else:
        friendly = f'{title or "The operation"} could not finish. Open the technical details for the exact error.'
    return friendly, technical


class Operation:
    """Progress for one background operation; parses byte counts from existing progress labels."""

    def __init__(self, op_id, action, title, component=None, *, cancellable=True, expected_bytes=None):
        self.id, self.action, self.title, self.component = op_id, action, title, component
        self.cancellable = cancellable
        self.expected_bytes = expected_bytes
        self.cancel = threading.Event()
        self.lock = threading.Lock()
        self.state = 'running'
        self.label = 'Starting…'
        self.fraction = None
        self.done = self.total = None
        self.estimated = False
        self.phase = 'working'
        self.message = ''
        self.technical = ''
        self.started = time.time()
        self.finished = None
        self.samples = collections.deque(maxlen=60)

    def progress(self, label, fraction=None):
        now = time.monotonic()
        label = ''.join(ch for ch in str(label)[:300] if ch.isprintable())
        with self.lock:
            if self.state != 'running':
                return
            self.label = label
            if fraction is not None:
                with contextlib.suppress(TypeError, ValueError):
                    self.fraction = max(0.0, min(1.0, float(fraction)))
            done = total = None
            estimated = False
            if match := _BYTES.search(label):
                done, total = int(match[1].replace(',', '')), int(match[2].replace(',', ''))
            elif match := _GB.search(label):
                done, total = int(float(match[1]) * GIB), int(float(match[2]) * GIB)
                estimated = True
            elif self.fraction is not None and self.expected_bytes:
                done, total = int(self.fraction * self.expected_bytes), int(self.expected_bytes)
                estimated = True
            if done is not None and total:
                if self.samples and done < self.samples[-1][1]:
                    self.samples.clear()  # A host ignored Range and the download restarted.
                self.done, self.total, self.estimated = done, total, estimated
                self.samples.append((now, done))
            lowered = label.casefold()
            if any(word in lowered for word in ('download', 'resuming', 'pulling', 'copying', 'restarting')):
                self.phase = 'downloading'
            elif any(word in lowered for word in ('verif', 'checking', 'checksum', 'validat')):
                self.phase = 'verifying'
            else:
                self.phase = 'working'

    def speed(self):
        if len(self.samples) < 2:
            return None
        end_time, end = self.samples[-1]
        start_time, start = next(((t, d) for t, d in self.samples if end_time - t <= 10), self.samples[0])
        if end_time - start_time < 1 or end < start:
            return None
        return (end - start) / (end_time - start_time)

    def finish(self, state, message='', technical=''):
        with self.lock:
            self.state, self.message, self.technical = state, message, technical
            self.finished = time.time()
            if state == 'completed' and self.fraction is not None:
                self.fraction = 1.0

    def snapshot(self):
        with self.lock:
            speed = self.speed() if self.state == 'running' else None
            eta = None
            if speed and self.total and self.done is not None and self.total > self.done:
                eta = (self.total - self.done) / speed
            return {'id': self.id, 'action': self.action, 'title': self.title, 'component': self.component,
                    'state': self.state, 'label': self.label, 'fraction': self.fraction, 'phase': self.phase,
                    'bytes_done': self.done, 'bytes_total': self.total, 'bytes_estimated': self.estimated,
                    'speed': speed, 'eta': eta, 'message': self.message, 'technical': self.technical,
                    'cancellable': self.cancellable and self.state == 'running' and not self.cancel.is_set(),
                    'cancelling': self.cancel.is_set() and self.state == 'running',
                    'started': self.started, 'finished': self.finished}


def native_pick(kind, title, initial=None):
    """Native Windows file/folder picker on its own Tk thread (WebView2 never sees real paths)."""
    result = {}

    def run():
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        with contextlib.suppress(tk.TclError):
            root.attributes('-topmost', True)
        try:
            if kind == 'folder':
                value = filedialog.askdirectory(parent=root, title=title, initialdir=initial or None, mustexist=False)
            else:
                types = {'gguf': (('GGUF model', '*.gguf'),), 'zip': (('Ollama ZIP archive', '*.zip'),)}[kind]
                value = filedialog.askopenfilename(parent=root, title=title, filetypes=types)
            result['value'] = value or None
        finally:
            root.destroy()

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join()
    return result.get('value')


def open_folder(path):
    os.startfile(path)  # type: ignore[attr-defined]


def _disk(path):
    """Free/total bytes for the nearest existing ancestor; never creates folders."""
    try:
        probe = Path(path)
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        usage = shutil.disk_usage(probe)
        return {'free': usage.free, 'total': usage.total}
    except (OSError, ValueError):
        return None


class LauncherController:
    def __init__(self, nx, data, *, preview=False, provision=None, voice_assets=None, comfy_setup=None,
                 picker=native_pick, opener=open_folder, setup_pc=False):
        backend = str(nx.ROOT / 'backend')
        if backend not in sys.path:
            sys.path.insert(0, backend)
        if provision is None:
            import windows_provision as provision
        if voice_assets is None:
            from app import voice_assets
        if comfy_setup is None:
            import comfy_setup
        self.nx, self.data, self.preview = nx, Path(data), preview
        self.provision, self.voice_assets, self.comfy = provision, voice_assets, comfy_setup
        self.picker, self.opener = picker, opener
        self.lock = threading.RLock()
        self.statuses = {key: nx.ComponentStatus('Not checked', 'Checking this PC…') for key in nx.COMPONENTS}
        self.split = {key: nx.ComponentStatus('Not checked', 'Checking this PC…') for key in ('comfyui', 'illustrations')}
        self.checked = False
        self.hardware = None
        self.voice_estimate = None
        self.services = None
        self.provider_port = None
        self.operation = None
        self.recommended_job = None
        self.catalog_lock = threading.Lock()
        self.catalog_retry_after = 0
        self.update_lock = threading.Lock()
        self.update_retry_after = 0
        self.worker = None
        self.busy = False
        self.history = collections.deque(maxlen=20)
        self.last = {}           # component -> (state, friendly message, technical)
        self.retry = {}          # component -> (action, params)
        self.session = 'idle'    # idle | starting | running | stopping
        self.notice = None
        self.setup_pc = setup_pc and not preview
        self.starter_label = None
        self.events = queue.Queue()
        self.stopping = False
        self.stop_thread = None
        self.sequence = 0
        self._build = None

    # ----- background work -------------------------------------------------
    def _run(self, action, title, fn, *, component=None, cancellable=True, expected_bytes=None,
             rescan=True, params=None, on_error=None):
        with self.lock:
            if self.stopping:
                raise ActionError('The launcher is closing.', 409)
            if self.busy:
                raise ActionError('Another operation is still running. Wait for it or cancel it first.', 409)
            self.sequence += 1
            op = Operation(f'op-{self.sequence}', action, title, component, cancellable=cancellable,
                           expected_bytes=expected_bytes)
            self.operation = op
            self.busy = True
            if component:
                self.last[component] = ('Working', title, '')
                if params is not None:
                    self.retry[component] = (action, params)

        def work():
            try:
                result = fn(op)
                if op.cancel.is_set():
                    op.finish('cancelled', 'Cancelled. Saved downloads are kept and resume next time where supported.')
                else:
                    op.finish('completed', result if isinstance(result, str) else 'Done.')
            except Exception as error:  # Shown to the player; partial downloads resume next time.
                friendly, technical = friendly_error(error, title)
                cancelled = op.cancel.is_set() or error.__class__.__name__ == 'ProvisionCancelled'
                op.finish('cancelled' if cancelled else 'failed',
                          'Cancelled. Saved downloads are kept and resume next time where supported.' if cancelled else friendly,
                          '' if cancelled else technical)
                if on_error:
                    with contextlib.suppress(Exception):
                        on_error(op)
            finally:
                snap = op.snapshot()
                with self.lock:
                    self.history.appendleft(snap)
                    if op.component:
                        state = {'completed': 'Completed', 'failed': 'Failed', 'cancelled': 'Cancelled'}[snap['state']]
                        self.last[op.component] = (state, snap['message'], snap['technical'])
                try:
                    if rescan and not self.stopping:
                        self._scan()
                finally:
                    with self.lock:
                        self.busy = False

        self.worker = threading.Thread(target=work, name=f'nexus-launcher-{action}', daemon=False)
        self.worker.start()
        return op

    def _scan(self):
        checks, estimate = self.nx.component_snapshot(self.data, self.hardware, active_port=self.provider_port,
                                                      owned_store=getattr(self.services, 'ollama_store', None))
        split = self.split_images(checks.get('images'))
        with self.lock:
            self.statuses.update(checks)
            self.split = split
            self.voice_estimate = estimate
            self.checked = True

    def split_images(self, images):
        """Separate the ComfyUI runtime from its model files using the same size-only checks."""
        CS = self.nx.ComponentStatus
        expected = sum(row[3] for row in self.comfy.MODELS)
        if images is None:
            return {'comfyui': CS('Not checked', ''), 'illustrations': CS('Not checked', '', size=expected)}
        responding = 'ComfyUI responding' in images.detail
        service = ('The ComfyUI service answered its status check.' if responding else
                   'The ComfyUI service was not reached; NEXUS starts it when an illustration is requested.')
        if not images.location:
            return {'comfyui': CS('Responding' if responding else 'Unknown',
                                  'No portable ComfyUI folder is selected. Choose or install one under Models. ' + service),
                    'illustrations': CS('Unknown', 'Model files are checked once a ComfyUI folder is selected.', size=expected)}
        if images.state in ('Missing', 'Unknown'):
            return {'comfyui': images._replace(size=None), 'illustrations': CS(images.state, images.detail, images.location, expected)}
        root = Path(images.location)

        def missing(checks):
            out = []
            for label, path, size in checks:
                try:
                    info = self.nx.local_path_info(path)
                except OSError:
                    info = None
                if info is None or not stat.S_ISREG(info.st_mode) or (size is not None and info.st_size != size):
                    out.append(label)
            return out
        parts = missing([('portable Python', root / 'python_embeded/python.exe', None),
                         ('ComfyUI entry point', root / 'ComfyUI/main.py', None),
                         ('GGUF node', root / 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py', None)])
        models = missing([(name, root / 'ComfyUI/models' / sub / name, size) for sub, name, _, size, _ in self.comfy.MODELS])
        comfy = (CS('Incomplete', f'Missing: {", ".join(parts)}. {service}', str(root)) if parts else
                 CS('Files found', f'Portable runtime and GGUF node found; no node load tested. {service}', str(root)))
        art = (CS('Incomplete' if len(models) < len(self.comfy.MODELS) else 'Missing',
                  f'Missing or wrong size: {", ".join(models)}.', str(root / 'ComfyUI/models'), expected) if models else
               CS('Files found', 'Qwen-Image 2.1 files have the pinned sizes; no hash or render tested.',
                  str(root / 'ComfyUI/models'), expected))
        return {'comfyui': comfy, 'illustrations': art}

    def start_detect(self):
        def detect(_op):
            try:
                hardware = self.provision.hardware(self.data)
            except (OSError, self.provision.ProvisionUnavailable):
                hardware = {}
            with self.lock:
                self.hardware = hardware
            return 'Hardware and components checked. Nothing was downloaded or started.'
        return self._run('recheck', 'Checking this PC', detect, cancellable=False)

    def cancel(self):
        with self.lock:
            op = self.operation
            if op is None or op.state != 'running' or not op.cancellable:
                raise ActionError('Nothing cancellable is running.', 409)
            op.cancel.set()
            op.label = 'Cancelling where possible…'
        return {'ok': True, 'message': 'Cancelling. A request already accepted by a local service may still finish.'}

    # ----- passive views -----------------------------------------------------
    def build(self):
        if self._build is None:
            try:
                from app.build_info import build_info
                info = dict(build_info())
            except Exception:  # A dev checkout without backend still shows something honest.
                info = {'version': None, 'build_id': None, 'channel': None}
            info.setdefault('version', None)
            if not info.get('build_id') or not (self.nx.ROOT / 'build-info.json').is_file():
                info['build_id'] = info.get('build_id') or 'dev'
                info['channel'] = info.get('channel') or 'development'
            self._build = info
        return self._build

    def _config(self):
        try:
            return self.nx.passive_launcher_config(self.data)
        except self.nx.PASSIVE_ERRORS:
            return {}

    def _skipped(self):
        skipped = self._config().get('skipped_components')
        return {key for key in skipped if key in OPTIONAL} if isinstance(skipped, list) else set()

    def hardware_summary(self):
        hw = self.hardware
        if hw is None:
            return None
        if not hw:
            return {'detected': False}
        gpu = hw.get('gpu') or (hw.get('gpu_vendor') if hw.get('amd_vulkan') else None)
        features = hw.get('cpu_features') or ()
        backend = {'CUDA': 'NVIDIA CUDA candidate', 'Vulkan': 'Vulkan candidate (AMD untested)',
                   'CPU': 'CPU fallback'}.get(hw.get('backend_candidate', ''), 'Not confirmed')
        return {'detected': True, 'gpu': gpu or None, 'gpu_vendor': hw.get('gpu_vendor'),
                'vram_bytes': hw.get('vram_bytes') or None, 'ram_bytes': hw.get('ram_bytes') or None,
                'ram_available_bytes': hw.get('ram_available_bytes') if hw.get('ram_bytes') else None,
                'cpu_arch': hw.get('arch'), 'cpu_logical': hw.get('cpu_logical'),
                'cpu_feature': features[-1] if features else None, 'backend': hw.get('backend_candidate'),
                'backend_label': backend, 'disk_free_bytes': hw.get('disk_free_bytes')}

    def _fits(self, key):
        return self.provision.profile_fits(self.hardware or {}, key)

    def _choices(self):
        hw = self.hardware or {}
        selected = self._config().get('hardware_profile')
        manual = selected if selected in self.provision.HARDWARE_PROFILES else None
        return self.provision.story_choices(hw, {'hardware_profile': manual}) if hw else []

    def profile_info(self):
        p = self.provision
        hw = self.hardware or {}
        selected = self._config().get('hardware_profile')
        selected = selected if selected in p.HARDWARE_PROFILES else 'automatic'
        suggested = p.recommended_profile(hw) if hw else None
        image_bytes = sum(row[3] for row in self.comfy.MODELS)
        gpu = self.comfy.describe_gpu(hw) if hw else None
        voice_bytes = self.voice_assets.ARCHIVE_BYTES + self.voice_assets.ESPEAK_MSI_BYTES
        options = []
        for key, (label, video, host, disk) in p.HARDWARE_PROFILES.items():
            narrators = [{'label': item['label'], 'model': item['model'], 'bytes': item['bytes'],
                          'context': item['context'], 'recommended': bool(item.get('recommended'))}
                         for item in (p.story_choices(hw, {'hardware_profile': key}) if hw else [])]
            options.append({'key': key, 'label': label, 'min_vram_gib': video, 'min_ram_gib': host,
                            'min_disk_gib': disk, 'fits': self._fits(key) if hw else None, 'narrators': narrators})
        choices = next((option['narrators'] for option in options
                        if option['key'] == (suggested if selected == 'automatic' else selected)), None)
        choices = choices if choices is not None else self._choices()
        starter = next((item for item in choices if item['label'] == self.starter_label), choices[0] if choices else None)
        return {
            'selected': selected, 'suggested': suggested,
            'suggested_label': p.HARDWARE_PROFILES[suggested][0] if suggested else None,
            'options': options,
            'images': {'bytes': image_bytes, 'gpu': gpu,
                       'note': 'Qwen-Image 2.1 through a local ComfyUI. Automatic setup needs an NVIDIA or AMD GPU; '
                               'AMD is untested. Per-profile image speed has not been measured.'},
            'voice': {'bytes': voice_bytes, 'note': 'Kokoro voice runs offline on the CPU. Optional.'},
            'context': {'default': starter['context'] if starter else None,
                        'note': 'Estimated starting context for the fresh narrator. Existing stories keep their saved context.'},
        }

    def _display(self, key, status, skipped):
        raw = status.state
        op = self.operation
        if op is not None and op.state == 'running' and op.component == group(key):
            return {'downloading': ('Downloading', 'active'), 'verifying': ('Verifying', 'active')}.get(
                op.phase, ('Working', 'active'))
        last = self.last.get(group(key))
        if last and last[0] == 'Failed':
            return 'Failed', 'bad'
        if raw in READY[key]:
            return 'Ready', 'good'
        if raw == 'Not checked':
            return 'Checking', 'muted'
        if key in OPTIONAL and key in skipped:
            return 'Optional – skipped', 'muted'
        mapping = {'Missing': ('Missing', 'warn'), 'Unavailable': ('Missing', 'bad'), 'Not listed': ('Missing', 'warn'),
                   'Incomplete': ('Incomplete', 'warn'), 'Offline': ('Offline', 'warn'),
                   'Not started': ('Not started', 'muted')}
        return mapping.get(raw, ('Unknown', 'muted'))

    def _summary(self, key, state):
        text = {
            ('app', 'Ready'): 'Program files are in place.',
            ('webview', 'Ready'): 'Microsoft Edge WebView2 is available for the reader window.',
            ('webview', 'Missing'): 'The reader window needs Microsoft Edge WebView2. Repair NEXUS Setup to restore it.',
            ('runtime', 'Ready'): 'The local model service is available.',
            ('runtime', 'Missing'): 'No local Ollama was found. Play can install the pinned release, or use a local ZIP.',
            ('runtime', 'Offline'): 'The selected Ollama server is not answering. Start it or choose another source.',
            ('narrator', 'Ready'): 'A local narrator model is listed by Ollama.',
            ('narrator', 'Missing'): 'No matching narrator is listed. Open Models to import or download one.',
            ('semantic', 'Ready'): 'Pinned semantic recall files are present.',
            ('semantic', 'Missing'): 'Optional. Text search works without it.',
            ('comfyui', 'Ready'): 'A portable ComfyUI is available for illustrations.',
            ('comfyui', 'Unknown'): 'Optional. No ComfyUI folder is selected yet; stories work without illustrations.',
            ('comfyui', 'Missing'): 'Optional. Stories work without illustrations.',
            ('illustrations', 'Ready'): 'Qwen-Image 2.1 model files are in place.',
            ('illustrations', 'Unknown'): 'Optional. Checked once a ComfyUI folder is selected.',
            ('illustrations', 'Missing'): 'Optional. Image model files for scenes and portraits.',
            ('voice', 'Ready'): 'Offline voice assets passed their checks.',
            ('voice', 'Missing'): 'Optional. Install the offline storyteller voice when you want narration audio.',
        }.get((key, state))
        if text:
            return text
        return {'Failed': 'The last setup attempt failed. See the message below.',
                'Incomplete': 'Some files are missing or did not pass checks. Existing files were not changed.',
                'Optional – skipped': 'Skipped. You can install it at any time.',
                'Downloading': 'Downloading now.', 'Verifying': 'Checking files now.', 'Working': 'Working…',
                'Checking': 'Checking without downloading or starting anything…',
                'Not started': 'A managed model folder is selected; Ollama starts with Play.'}.get(
            state, 'Status could not be confirmed. Recheck, or open technical details.')

    def _actions(self, key, state, status):
        acts = []
        add = lambda action, label, kind='secondary': acts.append({'id': action, 'label': label, 'kind': kind})
        if state == 'Failed' and group(key) in self.retry:
            add('retry', 'Retry', 'primary')
        if key in ('app', 'webview'):
            add('recheck', 'Verify')
            add('repair_info', 'Repair…', 'primary' if state != 'Ready' else 'secondary')
        elif key == 'runtime':
            if status.state in ('Missing', 'Incomplete') and not self.session == 'running':
                add('runtime_install', 'Install', 'primary')
            add('runtime_verify', 'Verify')
            add('runtime_zip', 'Locate existing files…')
            add('view_models_source', 'Use existing Ollama…')
        elif key == 'narrator':
            add('view_models', 'Manage models', 'primary' if state != 'Ready' else 'secondary')
            add('recheck', 'Verify')
        elif key == 'semantic':
            if state != 'Checking':
                add('semantic_plan', 'Verify' if state == 'Ready' else 'Install / verify…', 'secondary' if state == 'Ready' else 'primary')
            add('semantic_locate', 'Locate existing files…')
        elif key == 'comfyui':
            add('view_images', 'Install / choose…', 'primary' if state in ('Missing', 'Incomplete', 'Unknown') else 'secondary')
            add('recheck', 'Verify')
        elif key == 'illustrations':
            if state in ('Missing', 'Incomplete'):
                add('images_install', 'Install', 'primary')
            add('images_install_local', 'Locate existing files…')
            add('recheck', 'Verify')
        elif key == 'voice':
            if state != 'Ready' and self.voice_estimate is not None:
                add('voice_install', 'Install', 'primary')
            add('voice_local', 'Locate existing files…')
            add('recheck', 'Verify')
        if key in OPTIONAL and state not in ('Ready',):
            add('unskip' if state == 'Optional – skipped' else 'skip', 'Show again' if state == 'Optional – skipped' else 'Skip')
        return acts

    def cards(self):
        skipped = self._skipped()
        rows = []
        for key, title in CARD_TITLES.items():
            status = (self.split.get(key) if key in self.split else self.statuses.get(key)) or self.nx.ComponentStatus('Not checked', '')
            state, tone = self._display(key, status, skipped)
            last = self.last.get(group(key))
            rows.append({'key': key, 'title': title, 'optional': key in OPTIONAL, 'state': state, 'tone': tone,
                         'raw_state': status.state, 'summary': self._summary(key, state), 'detail': status.detail,
                         'location': status.location, 'size': status.size,
                         'last': {'state': last[0], 'message': last[1], 'technical': last[2]} if last else None,
                         'actions': self._actions(key, state, status)})
        return rows

    def play_gate(self):
        if self.session == 'running':
            return False, 'NEXUS is running.'
        if self.session in ('starting', 'stopping'):
            return False, 'Please wait…'
        if not self.checked:
            return False, 'Checking this PC…'
        if self.statuses['app'].state != 'Installed':
            return False, 'Application files are incomplete. Open Repair.'
        if self.statuses['webview'].state != 'Ready':
            return False, 'WebView2 is required for the reader. Open Repair.'
        if self.busy:
            return False, 'Wait for the current operation to finish.'
        return True, ''

    def state(self):
        with self.lock:
            choices = self._choices()
            labels = [item['label'] for item in choices]
            selected = self.starter_label if self.starter_label in labels else (labels[0] if labels else None)
            can_play, blocker = self.play_gate()
            runtime = self.statuses['runtime']
            return {
                'setup_pc': self.setup_pc, 'preview': self.preview, 'build': self.build(), 'busy': self.busy, 'checked': self.checked,
                'session': self.session, 'notice': self.notice,
                'hardware': self.hardware_summary(), 'profile': self.profile_info(),
                'starter': {'selected': selected,
                            'choices': [{'label': i['label'], 'model': i['model'], 'bytes': i['bytes'],
                                         'context': i['context'], 'recommended': bool(i.get('recommended'))}
                                        for i in choices]},
                'components': self.cards(),
                'recommended_image_gpu': self._config().get('recommended_image_gpu', 'automatic'),
                'recommended_setup': self.recommended_job.snapshot() if self.recommended_job else None,
                'operation': self.operation.snapshot() if self.operation else None,
                'history': list(self.history)[:12],
                'can_play': can_play and not self.preview, 'play_blocker': 'Preview mode: Play is disabled.' if self.preview else blocker,
                'runtime_archive_bytes': runtime.size,
                'voice_estimate': list(self.voice_estimate) if self.voice_estimate else None,
                'updates': self.updates(),
            }

    def updates(self):
        config, build = self._config(), self.build()
        auto, checked = config.get('update_auto'), config.get('update_checked')
        auto = auto if type(auto) is bool else None  # None: the player has not been asked yet.
        available = None
        if auto and build.get('channel') != 'development':
            try:
                release = self.provision.check_app_release(config.get('update_release'))
                if self.provision.newer_version(release['version'], build.get('version')):
                    available = release['name']
            except ValueError:
                pass
        return {'auto': auto, 'checked': checked if type(checked) is int and checked > 0 else None,
                'available': available, 'url': self.provision.APP_RELEASES_PAGE}

    def storage(self):
        config = self._config()
        saved = self.nx.passive_saved_settings(self.data) or {}
        try:
            from app import semantic_recall
            semantic = Path(os.environ['LOCALAPPDATA']) / 'NEXUSDungeon/models/semantic' / semantic_recall.MODEL_REVISION
        except Exception:
            semantic = None
        model_dir = config.get('model_dir') or self.provision.ollama_setting('OLLAMA_MODELS') or str(
            Path(os.environ.get('USERPROFILE') or Path.home()) / '.ollama' / 'models')
        comfy = config.get('comfy_dir') or saved.get('comfy_dir')
        rows = [
            ('data', 'NEXUS data', 'Stories, settings and launcher preferences.', self.data),
            ('logs', 'Logs', 'Startup and setup logs for troubleshooting.', self.data / 'logs'),
            ('models', 'Narrator model folder', 'Ollama keeps narrator weights here (setting; not scanned).', Path(model_dir)),
            ('active_store', 'Active managed store', 'The folder used by the Ollama that NEXUS started.',
             getattr(self.services, 'ollama_store', None)),
            ('comfy', 'ComfyUI folder', 'Portable ComfyUI used for illustrations.', Path(comfy) if isinstance(comfy, str) and comfy else None),
            ('semantic', 'Semantic memory files', 'Optional MiniLM recall files.', semantic),
            ('voice', 'Voice files', 'Optional Kokoro voice and eSpeak NG files.', self.voice_assets.model_root(self.data).parent),
            ('install', 'Installed program', 'Application files (repair with NEXUS Setup).', self.nx.ROOT),
        ]
        out = []
        for key, title, about, path in rows:
            if path is None:
                continue
            try:
                exists = self.nx.local_path_info(Path(path)) is not None if key not in ('models',) else None
            except OSError:
                exists = None
            out.append({'key': key, 'title': title, 'about': about, 'path': str(path), 'exists': exists,
                        'disk': _disk(path), 'can_open': bool(exists) or key == 'models'})
        return {'rows': out}

    def diagnostics(self):
        with self.lock:
            operations = {key: (value[0], value[1]) for key, value in self.last.items()}
            redacted = self.nx.component_diagnostics(self.statuses, operations)
            build = self.build()
            hw = self.hardware_summary() or {}
            tier = self.profile_info()
            lines = [redacted, '',
                     f'Build: {build.get("version") or "unknown"} · {build.get("build_id") or "dev"} · {build.get("channel") or "unknown"}',
                     f'Hardware profile: {tier["selected"]} (suggested: {tier["suggested"] or "none"})',
                     f'Backend candidate: {hw.get("backend") or "unknown"} · VRAM '
                     f'{(hw.get("vram_bytes") or 0) / GIB:.1f} GiB · RAM {(hw.get("ram_bytes") or 0) / GIB:.0f} GiB',
                     f'Launcher session: {self.session}']
            cards = self.cards()
            technical = {
                'components': [{'key': c['key'], 'title': c['title'], 'raw_state': c['raw_state'], 'detail': c['detail'],
                                'location': c['location'], 'size': c['size'], 'last': c['last']} for c in cards],
                'hardware': self.hardware, 'build': build,
                'runtime': {'python': platform.python_version(), 'platform': platform.platform(),
                            'data_dir': str(self.data), 'logs': str(self.data / 'logs')},
                'history': list(self.history)[:12],
            }
            return {'redacted': '\n'.join(lines),
                    'friendly': [{'key': c['key'], 'title': c['title'], 'state': c['state'], 'tone': c['tone'],
                                  'summary': c['summary']} for c in cards],
                    'technical': json.dumps(technical, indent=2, default=str)}

    def models(self):
        from app.defaults import ORION_ALIAS, ORION_SOURCE
        nx, provision = self.nx, self.provision
        config = nx.passive_launcher_config(self.data)
        port, inventory, status = nx.passive_ollama(config, self.provider_port)
        rows = inventory or []
        advertised = nx.local_models({'models': rows})
        owned_store = getattr(self.services, 'ollama_store', None)
        names = set(provision.present_store_models(owned_store, advertised) if owned_store is not None else advertised)
        disk_store, disk_models = None, {}
        if not port and not config.get('ollama_address'):
            with contextlib.suppress(*nx.PASSIVE_ERRORS):
                disk_store, disk_models = provision.offline_model_inventory(self.data, config, nx.local_path_info)
        pending = config.get('default_model')
        current = (nx.passive_saved_settings(self.data) or {}).get('default_model', '')
        api = getattr(self.services, 'api', None) if self.services is not None else None
        if api:
            with contextlib.suppress(*nx.PASSIVE_ERRORS):
                current = nx.call(api, '/api/settings').get('default_model') or ''
        default = pending['model'] if isinstance(pending, dict) and isinstance(pending.get('model'), str) else current
        installed = {r['name'].casefold(): r.get('size', 0) for r in rows if r.get('name') in names}
        real = {r['name'].casefold(): r['name'] for r in rows if r.get('name') in names}
        incomplete = {name.casefold(): name for name in advertised if name not in names}
        for name, present in disk_models.items():
            if not nx.local_models({'models': [{'name': name}]}):
                continue
            key = name.casefold()
            if present:
                installed[key], real[key] = None, name
            else:
                incomplete[key] = name
        chosen_folder = config.get('model_dir')
        if port:
            location = f'{status.location} · Active store: {owned_store}' if owned_store else f'{status.location} · Server store not reported'
        elif disk_store is not None:
            location = f'Ollama offline · Checked local folder: {disk_store}'
        else:
            location = status.detail + (f' Managed folder: {chosen_folder}' if isinstance(chosen_folder, str) and chosen_folder else '')
        found = ('Files present · Ollama offline' if disk_store is not None else
                 'Files present' if owned_store is not None else 'Listed; unverified')
        out, listed = [], set()

        def row(name, label, size, *, catalog, recommended=False, context=None):
            key = name.casefold()
            have, partial = key in installed, key in incomplete
            status_text = found if have else 'Files incomplete' if partial else 'Available' if catalog and (inventory is not None or disk_store is not None) else 'Unknown'
            out.append({'id': name, 'label': label, 'size': size, 'installed': have, 'incomplete': partial,
                        'default': bool(default) and key == default.casefold(), 'recommended': recommended,
                        'catalog': catalog, 'status': status_text,
                        'suggested_context': 122880 if 'rpbizkit-gemma4-v2-26b' in key and 'RTX 5080' in str((self.hardware or {}).get('gpu', '')).upper() else max(65536, context or 65536),
                        'context': provision.setup_context([name], name, config=config),
                        'can_download': catalog and not have and (inventory is not None or disk_store is not None),
                        'can_default': have, 'can_remove': have, 'can_details': have and bool(port),
                        'can_configure_orion': key == ORION_SOURCE.casefold() and have and bool(port) and ORION_ALIAS not in installed,
                        'is_orion_alias': key == ORION_ALIAS})

        for item in provision.story_choices(self.hardware or {}, config):
            name = real.get(item['model'].casefold(), item['model'])
            label = nx.narrator_label(name) if name.casefold() in (ORION_SOURCE.casefold(), provision.MEROMERO['model'].casefold()) else item['label']
            row(name, label, item['bytes'], catalog=True, recommended=bool(item.get('recommended')), context=item['context'])
            listed.add(item['model'].casefold())
        for key, size in sorted(installed.items()):
            if key not in listed:
                row(real[key], nx.narrator_label(real[key]), size, catalog=False)
                listed.add(key)
        for key, model in sorted(incomplete.items()):
            if key not in listed:
                row(model, nx.narrator_label(model), None, catalog=False)
        source = ('server' if config.get('ollama_address') else 'folder' if config.get('model_dir') else 'automatic')
        checked = config.get('catalog_checked')
        if type(checked) is not int or not 0 < checked <= time.time():
            checked = 0
        return {'catalog_auto': config.get('catalog_auto') is True, 'catalog_checked': checked,
                'catalog_revision': provision.current_story_catalog(config)['revision'],
                'rows': out, 'location': location, 'inventory': inventory is not None, 'port_known': bool(port), 'port': port,
                'disk_store': str(disk_store) if disk_store else None, 'default': default, 'running': bool(api), 'orion_alias': ORION_ALIAS, 'orion_source': ORION_SOURCE,
                'source': {'mode': source, 'address': config.get('ollama_address') or '', 'folder': config.get('model_dir') or ''},
                'note': '' if inventory is not None else
                ('Ollama will start automatically when you download a model. Existing local models are kept.' if disk_store is not None else
                 'The model list is unavailable. Start the selected Ollama and refresh before downloading.')}

    def images(self):
        extra = [self._config().get('comfy_dir') or '']
        api = getattr(self.services, 'api', None) if self.services is not None else None
        if api:
            with contextlib.suppress(Exception):
                extra.append(self.nx.call(api, '/api/settings').get('comfy_dir') or '')
        rows = self.comfy.detect(extra)
        gpu = self.comfy.describe_gpu(self.hardware or {})
        return {'rows': [{'folder': str(r['folder']), 'ready': bool(r['ready']), 'portable': bool(r['portable']),
                          'gguf_node': bool(r['gguf_node'])} for r in rows],
                'gpu': gpu, 'running': bool(api), 'offline_files': list(self.comfy.offline_filenames(gpu))}

    # ----- actions -----------------------------------------------------------
    def dispatch(self, action, params):
        if not isinstance(action, str) or not isinstance(params, dict):
            raise ActionError('Unsupported request.')
        handler = getattr(self, 'act_' + action, None) if re.fullmatch(r'[a-z_]{2,40}', action) else None
        if handler is None:
            raise ActionError('Unknown launcher action.', 404)
        if self.preview and action in PREVIEW_BLOCKED:
            raise ActionError('Preview mode: this action is disabled. Nothing was downloaded or started.', 403)
        return handler(params)

    @staticmethod
    def _text(params, key, *, required=True, limit=1024):
        value = params.get(key)
        if value is None and not required:
            return None
        if not isinstance(value, str) or not value.strip() or len(value) > limit or '\x00' in value:
            raise ActionError(f'Missing or invalid {key}.')
        return value.strip()

    def _op(self, op):
        return {'ok': True, 'operation': op.snapshot()}

    def _idle(self, what='this'):
        if self.session == 'running':
            raise ActionError(f'Stop NEXUS before changing {what}.', 409)

    def act_recheck(self, _params):
        return self._op(self.start_detect())

    def act_retry(self, params):
        key = group(self._text(params, 'component', limit=20))
        if key not in self.retry:
            raise ActionError('There is nothing to retry for this component.', 409)
        action, saved = self.retry[key]
        return self.dispatch(action, dict(saved))

    def act_set_profile(self, params):
        choice = self._text(params, 'profile', limit=20)
        if choice != 'automatic' and choice not in self.provision.HARDWARE_PROFILES:
            raise ActionError('Unknown hardware profile.')
        if self.busy or self.session != 'idle':
            raise ActionError('Wait until NEXUS is idle before changing the profile.', 409)
        self.nx.update_launcher(self.data, hardware_profile=None if choice == 'automatic' else choice)
        self.starter_label = None
        return {'ok': True, 'message': 'Profile saved. Installed models, story context and optional components were not changed.'}

    def act_select_starter(self, params):
        label = self._text(params, 'label', limit=300)
        if label not in [item['label'] for item in self._choices()]:
            raise ActionError('That narrator is not offered for this profile.')
        self.starter_label = label
        return {'ok': True, 'message': 'Starter narrator selected for a fresh setup.'}

    def act_skip(self, params, skip=True):
        key = self._text(params, 'component', limit=20)
        if key not in OPTIONAL:
            raise ActionError('Only optional components can be skipped.')
        skipped = self._skipped()
        skipped = (skipped | {key}) if skip else (skipped - {key})
        self.nx.update_launcher(self.data, skipped_components=sorted(skipped) or None)
        return {'ok': True, 'message': f'{CARD_TITLES[key]} {"skipped" if skip else "shown again"}.'}

    def act_unskip(self, params):
        return self.act_skip(params, skip=False)

    def act_play(self, _params):
        nx = self.nx

        def play(op):
            if self.services:
                self.services.close()
            self.provider_port = None
            self.services = nx.Services(self.data)
            self.services.rp_5080 = 'RTX 5080' in str((self.hardware or {}).get('gpu', '')).upper()

            def port(value):
                self.provider_port = value

            def stage(name):
                op.component = 'narrator' if name == 'narrator' else 'app'

            opened = nx.launch_session(self.data, self.services, rec, op.progress, op.cancel, stage=stage, on_port=port)
            with self.lock:
                if opened and not op.cancel.is_set():
                    op.cancellable = False  # Play handed off to the reader; only Stop/Close now ends it.
                    self.session = 'running'
                    self.notice = {'tone': 'good', 'text': 'NEXUS is running. Close the reader to stop local services.'}
                    self.events.put('opened')
                    return 'NEXUS opened in its reader window.'
            self._drop_services()
            return 'Play cancelled.'

        def failed(_op):
            self._drop_services()

        with self.lock:
            can, reason = self.play_gate()
            if not can:
                raise ActionError(reason, 409)
            choices = self._choices()
            rec = next((item for item in choices if item['label'] == self.starter_label), choices[0] if choices else None)
            self.session = 'starting'
            try:
                op = self._run('play', 'Starting NEXUS', play, component='runtime', params={}, on_error=failed)
            except ActionError:
                self.session = 'idle'
                raise
            op_thread = self.worker

        def settle():
            op_thread.join()
            with self.lock:
                if self.session == 'starting':
                    self.session = 'idle'
        threading.Thread(target=settle, daemon=True).start()
        return self._op(op)

    def _drop_services(self):
        services = self.services
        self.services = None
        self.provider_port = None
        if services:
            services.close()

    def act_stop_session(self, _params):
        if self.session != 'running' or not self.services:
            raise ActionError('NEXUS is not running.', 409)
        self._stop_session('NEXUS stopped. Local services were shut down.')
        return {'ok': True, 'message': 'Stopping NEXUS and saving…'}

    def _stop_session(self, message, tone='good'):
        with self.lock:
            if self.session == 'stopping':
                return
            self.session = 'stopping'
            services = self.services

        def stop():
            try:
                if services:
                    services.close()
            finally:
                with self.lock:
                    self.services = None
                    self.provider_port = None
                    self.session = 'idle'
                    self.notice = {'tone': tone, 'text': message}
                (self.data / 'instance.json').unlink(missing_ok=True)
                self.events.put('restore')
        self.stop_thread = threading.Thread(target=stop, name='nexus-launcher-stop', daemon=False)
        self.stop_thread.start()

    def active_desktop(self):
        with self.lock:
            desktop = self.services.children.get('desktop') if self.session == 'running' and self.services else None
        return desktop if desktop and desktop.poll() is None else None

    def act_show_reader(self, _params):
        desktop = self.active_desktop()
        if not desktop:
            raise ActionError('The reader window is not open.', 409)
        restore_window(desktop.pid)
        return {'ok': True}

    def act_repair_info(self, _params):
        return {'ok': True, 'title': 'Repair NEXUS',
                'message': 'Close NEXUS and run your existing Windows NEXUS Setup to repair the application or restore the '
                           'WebView2 prerequisite. Do not uninstall or remove the data folder. Then reopen the launcher and '
                           'choose Recheck.'}

    def _semantic_review(self):
        from recommended_setup import semantic_plan
        if not self.checked or self.busy or self.session != 'idle':
            raise ActionError('Wait until startup checks finish and NEXUS is idle.', 409)
        try:
            return semantic_plan(self)
        except self.nx.PASSIVE_ERRORS as error:
            raise ActionError('Could not safely check the semantic memory folder.', 409, str(error)) from error

    def act_semantic_plan(self, _params):
        with self.lock:
            review, _ = self._semantic_review()
            return {'ok': True, **review}

    def act_semantic_install(self, params):
        from recommended_setup import install_semantic
        with self.lock:
            review, step = self._semantic_review()
            if self._text(params, 'review', limit=64) != review['review']:
                raise ActionError('The model folder changed. Review semantic memory setup again.', 409)
            if step.mode not in ('install', 'verify'):
                raise ActionError(step.note, 409)
            return self._op(self._run('semantic_install', 'Setting up semantic memory',
                                      lambda op: install_semantic(self, step, op.progress, op.cancel),
                                      component='semantic', expected_bytes=step.download_bytes or None))

    def act_semantic_locate(self, _params):
        from app import semantic_recall
        folder = self.statuses['semantic'].location or 'the installed semantic model directory'
        return {'ok': True, 'title': 'Optional semantic memory',
                'message': 'Basic text search works without semantic memory. If you already have the pinned MiniLM files, '
                           'place the files below in a missing or empty model folder, then choose Verify. The launcher does '
                           'not overwrite existing files or install CPU dependencies.',
                'path': folder, 'files': list(semantic_recall.MODEL_FILES)}

    def act_runtime_verify(self, _params):
        self._idle('the model service')

        def check(op):
            self.provision.provision_ollama(self.data, op.progress, op.cancel, offline_only=True)
            return 'Managed files matched the local installation receipt. Ollama was not started.'
        return self._op(self._run('runtime_verify', 'Verifying managed Ollama', check, component='runtime', params={}))

    def act_runtime_zip(self, params):
        self._idle('the model service')
        archive = Path(self._text(params, 'path'))
        if archive.suffix.casefold() != '.zip' or not archive.is_absolute():
            raise ActionError('Choose the official Ollama ZIP file.')
        return self._op(self._run('runtime_zip', 'Installing Ollama from a local ZIP',
                                  lambda op: self.provision.provision_ollama(self.data, op.progress, op.cancel, local_archive=archive)
                                  and 'Verified and installed from the local ZIP. Nothing was downloaded or started.',
                                  component='runtime', params={'path': str(archive)}))

    def act_runtime_info(self, _params):
        release = self.provision._manifest()['ollama']['tag']
        arch = (self.hardware or {}).get('arch') or 'amd64'
        return {'ok': True, 'release': release, 'arch': arch, 'archive': f'ollama-windows-{arch}.zip',
                'bytes': self.statuses['runtime'].size}

    def act_runtime_install(self, _params):
        self._idle('the model service')
        size = self.statuses['runtime'].size

        def install(op):
            self.provision.provision_ollama(self.data, op.progress, op.cancel)
            return 'Ollama was downloaded, verified against its pinned SHA-256 and installed. It was not started.'
        return self._op(self._run('runtime_install', 'Installing Ollama', install, component='runtime',
                                  expected_bytes=size, params={}))

    def _recommended_plan(self, params):
        from recommended_setup import build_plan

        if not self.checked or self.busy or self.session != 'idle':
            raise ActionError('Wait until startup checks finish and NEXUS is idle.', 409)
        try:
            model = self._text(params, 'starter_model', required=False, limit=256)
            plan = build_plan(self, starter_model=model)
            if model and not any(r.key == 'narrator' and r.mode == 'install' and r.model == model for r in plan.rows):
                raise ActionError('That narrator is no longer available for this PC. Review setup again.', 409)
            return plan
        except self.nx.PASSIVE_ERRORS as error:
            raise ActionError('Setup could not inspect your current settings safely. Check Repair or Models.', 409,
                              str(error)) from error

    def act_recommended_plan(self, params):
        with self.lock:
            return {'ok': True, **self._recommended_plan(params).review()}

    def act_recommended_gpu(self, params):
        choice = self._text(params, 'gpu', limit=12)
        if choice not in ('automatic', 'nvidia', 'amd'):
            raise ActionError('Choose Automatic, NVIDIA or AMD.')
        with self.lock:
            if self.busy or self.session != 'idle':
                raise ActionError('Wait until NEXUS is idle before changing the illustration package.', 409)
            self.nx.passive_launcher_config(self.data)
            selected = None if choice == 'automatic' else choice
            self.nx.update_launcher(self.data, recommended_image_gpu=selected)
            if self.nx.passive_launcher_config(self.data).get('recommended_image_gpu') != selected:
                raise ActionError('Could not verify the illustration package choice.', 500)
        return {'ok': True, 'message': 'Illustration package preference saved. Ollama, existing images and adventures are unchanged.'}

    def act_recommended_install(self, params):
        from recommended_setup import Job, OPTIONAL

        review = self._text(params, 'review', limit=64)
        exclude = params.get('exclude', [])
        include = params.get('include', [])
        if any(not isinstance(values, list) or len(values) > len(OPTIONAL) or
               any(not isinstance(key, str) or key not in OPTIONAL for key in values)
               for values in (exclude, include)) or set(exclude) & set(include):
            raise ActionError('Choose only optional components to include or leave out, not both.')
        with self.lock:
            plan = self._recommended_plan(params)
            if review != plan.review()['review']:
                raise ActionError('Setup choices or local files changed. Review the new plan before installing.', 409)
            runnable = {row.key for row in plan.rows if row.mode in ('verify', 'install')}
            if set(include) - runnable:
                raise ActionError('A selected optional component cannot be installed or verified automatically.', 409)
            omitted = set(exclude) | {row.key for row in plan.rows if not row.default_selected and row.key not in include}
            if not runnable - omitted:
                raise ActionError('Nothing can be installed or verified automatically. Review the manual steps.', 409)
            job = Job(plan, omitted)
            if params.get('context') is not None:
                job.narrator_context = self._context_value(params['context'])
            op = self._run('recommended_install', 'Installing recommended setup',
                           lambda op: job.run(self, op, friendly_error))
            self.recommended_job = job
            return self._op(op)

    def act_voice_install(self, _params):
        if self.voice_estimate is None:
            raise ActionError('Voice download size is unknown. Recheck components or use local voice files.', 409)
        expected = self.voice_estimate[0]
        return self._op(self._run('voice_install', 'Installing the offline voice',
                                  lambda op: self.nx.recover_voice_pack(self.voice_assets, self.data, op.progress, op.cancel)
                                  or 'Voice assets installed and checked. The voice runs offline on the CPU.',
                                  component='voice', expected_bytes=expected, params={}))

    def act_voice_local(self, params):
        folder = Path(self._text(params, 'folder'))
        return self._op(self._run('voice_local', 'Installing the voice from local files',
                                  lambda op: self.nx.recover_voice_pack(self.voice_assets, self.data, op.progress, op.cancel,
                                                                        local_dir=folder)
                                  or 'Verified local voice files installed. Nothing was downloaded.',
                                  component='voice', params={'folder': str(folder)}))

    def act_pick(self, params):
        kind = self._text(params, 'kind', limit=10)
        titles = {'gguf': 'Choose a local narrator GGUF', 'zip': 'Choose the official Ollama ZIP',
                  'folder': self._text(params, 'title', required=False, limit=200) or 'Choose a folder'}
        if kind not in titles:
            raise ActionError('Unsupported picker.')
        return {'ok': True, 'path': self.picker(kind, titles[kind], self._text(params, 'initial', required=False))}

    def act_open_path(self, params):
        key = self._text(params, 'key', limit=20)
        row = next((r for r in self.storage()['rows'] if r['key'] == key), None)
        if row is None or not row['can_open']:
            raise ActionError('This folder does not exist yet.', 404)
        try:
            self.opener(row['path'])
        except OSError as error:
            raise ActionError(f'Could not open the folder. Find it here: {row["path"]}', 500, str(error))
        return {'ok': True}

    def act_app_update(self, params):
        # Network access only after the player turns update checks on. Nothing is downloaded or installed.
        enabled = params.get('enabled')
        if 'enabled' in params and type(enabled) is not bool:
            raise ActionError('Choose whether to check for new versions.')
        with self.update_lock:
            with self.lock:
                if enabled is not None:
                    self.nx.update_launcher(self.data, update_auto=enabled)
                config = self.nx.passive_launcher_config(self.data)
            if config.get('update_auto') is not True:
                return {'ok': True}
            now, last = int(time.time()), config.get('update_checked')
            if enabled is None and not params.get('force') and (
                    (type(last) is int and 0 <= now - last < 86400) or now < self.update_retry_after):
                return {'ok': True}
            try:
                release = self.provision.fetch_app_release()
                with self.lock:
                    self.nx.update_launcher(self.data, update_release=release, update_checked=now)
                self.update_retry_after = 0
                return {'ok': True}
            except (*self.nx.PASSIVE_ERRORS, RecursionError) as error:
                self.update_retry_after = now + 1800
                raise ActionError('Could not check for a new version. NEXUS still works offline.', 503) from error

    # Models ------------------------------------------------------------------
    def _provider(self, op, *, allow_provision=False):
        if self.services is not None and self.provider_port:
            return self.provider_port
        self.services = self.services or self.nx.Services(self.data)
        self.provider_port = self.services.use_ollama(op.cancel, op.progress, self.provision.provision_ollama,
                                                      allow_provision=allow_provision, require_models=False)
        return self.provider_port

    def _model_row(self, name):
        rows = self.models()
        row = next((r for r in rows['rows'] if r['id'] == name), None)
        if row is None:
            raise ActionError('That model is not in the current list. Refresh Models.', 404)
        return row, rows

    def act_catalog_update(self, params):
        # Network access only after the user enables catalog checks in Models.
        enabled = params.get('enabled')
        if 'enabled' in params and type(enabled) is not bool:
            raise ActionError('Choose whether to check for narrator updates.')
        with self.catalog_lock:
            with self.lock:
                config = self.nx.passive_launcher_config(self.data)
                if enabled is not None:
                    self.nx.update_launcher(self.data, catalog_auto=enabled)
                if not (enabled if enabled is not None else config.get('catalog_auto') is True):
                    return {'ok': True}
            now = int(time.time())
            last = config.get('catalog_checked')
            if enabled is None and not params.get('force') and (
                    (type(last) is int and 0 <= now - last < 86400) or now < self.catalog_retry_after):
                return {'ok': True}
            try:
                feed = self.provision.fetch_story_catalog()
                previous = self.provision.current_story_catalog(config)
                if feed != previous and feed['revision'] <= previous['revision']:
                    raise ValueError('The catalog revision must increase when its contents change.')
                with self.lock:
                    latest = self.nx.passive_launcher_config(self.data)
                    changes = dict(story_catalog=feed, catalog_checked=now)
                    if len(json.dumps(dict(latest, **changes))) > 60000:
                        raise ValueError('Not enough settings space')
                    self.nx.update_launcher(self.data, **changes)
                self.catalog_retry_after = 0
                return {'ok': True, 'updated': True}
            except (*self.nx.PASSIVE_ERRORS, RecursionError) as error:
                self.catalog_retry_after = now + 1800
                raise ActionError('Could not update narrator suggestions. The local list is still available.', 503) from error

    @staticmethod
    def _context_value(value):
        if type(value) is not int or not 2048 <= value <= 262144:
            raise ActionError('Choose a whole number between 2,048 and 262,144 tokens.')
        return value

    def _save_context(self, name, context):
        with self.lock:
            saved = self.nx.read_launcher(self.data).get('narrator_contexts')
            values = dict(saved) if isinstance(saved, dict) else {}
            values[name.casefold()] = self._context_value(context)
            self.nx.update_launcher(self.data, narrator_contexts=values)

    def act_models_context(self, params):
        name = self._text(params, 'name', limit=300)
        with self.lock:
            if self.busy:
                raise ActionError('Wait for the current operation to finish.', 409)
            row, _ = self._model_row(name)
            if not row['installed']:
                raise ActionError('Refresh Models and choose an installed narrator.', 409)
            context = self._context_value(params.get('context'))
            self._save_context(name, context)
        return {'ok': True, 'message': f'Saved {context:,} tokens. Applies to all stories using this narrator on the next Play.'}

    def act_models_download(self, params):
        name = self._text(params, 'name', limit=300)
        optimize = params.get('optimize', False)
        if not isinstance(optimize, bool):
            raise ActionError('Choose whether to optimize the narrator.')
        if optimize and self.session != 'idle':
            raise ActionError('Close the reader before optimizing a narrator.', 409)
        row, listing = self._model_row(name)
        if params.get('revision') is not None and params['revision'] != listing['catalog_revision']:
            raise ActionError('Narrator suggestions changed. Refresh Models before installing.', 409)
        if not row['can_download']:
            raise ActionError('Model already present, inventory unavailable, or not in the catalog. Nothing will be downloaded.', 409)

        context = self._context_value(params.get('context', row['context'])) if optimize else None

        def work(op):
            port = self._provider(op, allow_provision=True)
            store = getattr(self.services, 'ollama_store', None)

            def find_model():
                tags = self.nx.call(port, '/api/tags')
                if not isinstance(tags, dict) or not isinstance(tags.get('models'), list):
                    raise RuntimeError('Ollama could not list its models. Refresh Models and try again.')
                names = self.nx.local_models(tags)
                if store is not None:
                    names = self.provision.present_store_models(store, names)
                return next((tag for tag in names if tag.casefold() == name.casefold()), None)

            actual = find_model()
            if not actual:
                if store is not None:
                    self.provision._check_space(store, row['size'])
                self.provision.pull_model(f'http://{self.nx.LOOP}:{port}', name, op.progress, op.cancel)
                actual = find_model()
                if not actual:
                    raise RuntimeError('Ollama did not confirm a complete model. Refresh Models and retry.')
            if op.cancel.is_set() or not optimize:
                return f'{actual} is available locally.'
            self._save_context(actual, context)
            return self._select_narrator(actual, True, context) + f" New stories start with {context:,} tokens of context."
        return self._op(self._run('models_download', f'Downloading {row["label"]}', work,
                                  component='narrator', expected_bytes=row['size'],
                                  params={'name': name, 'optimize': optimize, 'context': context, 'revision': listing['catalog_revision']}))

    def act_models_import(self, params):
        path = self._text(params, 'path')
        try:
            alias = self.nx._manual_narrator_alias(self._text(params, 'alias', limit=200))
        except ValueError as error:
            raise ActionError(str(error))
        return self._op(self._run('models_import', f'Importing {Path(path).name}',
                                  lambda op: self.nx.import_gguf_narrator(self._provider(op), path, alias, op.progress, op.cancel,
                                                                          store=getattr(self.services, 'ollama_store', None))
                                  and f'Imported and verified {alias}. Choose “Use for new adventures” to make it the default.',
                                  component='narrator', params={'path': path, 'alias': alias}))

    def act_models_configure_orion(self, params):
        name = self._text(params, 'name', limit=300)
        row, rows = self._model_row(name)
        if not row['can_configure_orion']:
            raise ActionError('Choose the installed upstream Orion 26B model first.', 409)
        return self._op(self._run('models_configure_orion', 'Configuring Orion 26B',
                                  lambda op: self.nx.configure_orion_narrator(self._provider(op), name, op.cancel)
                                  and f'Configured {rows["orion_alias"]}. Choose “Use for new adventures” to make it the default.',
                                  component='narrator', params={'name': name}))

    def act_models_default(self, params):
        name = self._text(params, 'name', limit=300)
        keep = params.get('keep_existing')
        if not isinstance(keep, bool):
            raise ActionError('Choose whether existing adventures keep their narrator.')
        row, _ = self._model_row(name)
        if not row['installed']:
            raise ActionError('Choose a model listed by the local Ollama server.', 409)
        return self._op(self._run('models_default', 'Choosing the default narrator',
                                  lambda _op: self._select_narrator(name, keep),
                                  component='narrator', cancellable=False))

    def _select_narrator(self, name, keep, context=None):
        nx = self.nx
        api = getattr(self.services, 'api', None) if self.services is not None else None
        if api:
            nx.apply_default_model(api, name, keep)
            if nx.call(api, '/api/settings').get('default_model') != name:
                raise RuntimeError('NEXUS could not verify the narrator setting.')
            return f'{name} is the narrator for new adventures.'
        pending = {'model': name, 'keep_existing': keep}
        if context is not None:
            nx.update_launcher(self.data, default_model=pending, optimized_narrator={'model': name, 'context': context})
        else:
            nx.update_launcher(self.data, default_model=pending)
        if nx.read_launcher(self.data).get('default_model') != pending:
            raise RuntimeError('NEXUS could not verify the next-launch narrator setting.')
        return f'{name} is selected for the next Play.'

    def act_models_remove(self, params):
        name = self._text(params, 'name', limit=300)
        row, rows = self._model_row(name)
        if not row['installed']:
            raise ActionError('This model is not installed.', 409)
        if row['default'] and params.get('confirm_default') is not True:
            raise ActionError('Confirm uninstalling the default narrator first.', 409)

        def work(op):
            nx = self.nx
            port = rows['port'] or self._provider(op)
            if not rows['port']:
                store = getattr(self.services, 'ollama_store', None)
                if not store or not rows['disk_store'] or Path(store) != Path(rows['disk_store']):
                    raise RuntimeError('The active model folder changed. Refresh Models before uninstalling.')
            def inventory():
                tags = nx.call(port, '/api/tags')
                if not isinstance(tags, dict) or not isinstance(tags.get('models'), list):
                    raise RuntimeError('Ollama could not verify the model list.')
                return nx.local_models(tags)
            if name not in inventory():
                raise RuntimeError('The narrator is no longer listed. Refresh Models.')
            self.provision.delete_model(f'http://{nx.LOOP}:{port}', name)
            remaining = inventory()
            if name in remaining:
                raise RuntimeError('Ollama still lists the narrator. Refresh Models and retry.')
            config = nx.read_launcher(self.data)
            changes = {}
            overrides = config.get('narrator_contexts')
            if isinstance(overrides, dict) and name.casefold() in overrides:
                overrides.pop(name.casefold())
                changes['narrator_contexts'] = overrides or None
            for field in ('optimized_narrator', 'default_model'):
                value = config.get(field)
                if isinstance(value, dict) and str(value.get('model')).casefold() == name.casefold():
                    changes[field] = None
            if changes:
                nx.update_launcher(self.data, **changes)
            if row['default']:
                api = getattr(self.services, 'api', None)
                if api:
                    nx.apply_default_model(api, '', False)
                elif remaining:
                    self._select_narrator(remaining[0], False)
            return f'Uninstalled {name}.'
        return self._op(self._run('models_remove', f'Uninstalling {name}', work,
                                  component='narrator', cancellable=False))

    def act_models_details(self, params):
        from app.defaults import ORION_ALIAS
        name = self._text(params, 'name', limit=300)
        row, rows = self._model_row(name)
        if not row['installed']:
            return {'ok': True, 'details': None, 'message': 'The model is not installed or its files are incomplete.'}
        port = self.provider_port or rows['port']
        if not port:
            raise ActionError('The local Ollama server is not responding.', 409)
        try:
            result = self.nx._narrator_metadata(name, self.nx.call(port, '/api/show', {'model': name}, timeout=15))
        except Exception as error:
            friendly, technical = friendly_error(error, 'Reading model details')
            raise ActionError(friendly, 502, technical)
        result['parameters'] = (result.get('parameters') or '')[:800]
        result['note'] = ('Reserved NEXUS Orion identifier. The NEXUS alias recipe reuses weights; it is not a fine-tune.'
                          if name.casefold() == ORION_ALIAS else '')
        return {'ok': True, 'details': result}

    def act_models_source(self, params):
        mode = self._text(params, 'mode', limit=12)
        if mode == 'automatic':
            settings, message = {'model_dir': None, 'ollama_address': None}, 'Using automatic detection.'
        elif mode == 'folder':
            folder = self._text(params, 'folder')
            if not Path(folder).is_absolute():
                raise ActionError('Choose an absolute local folder.')
            settings, message = {'model_dir': folder, 'ollama_address': None}, 'Model folder selected. Existing files were not moved.'
        elif mode == 'server':
            address = self._text(params, 'address', limit=200)
            port = self.nx.loopback_ollama_port(address)
            if port is None:
                raise ActionError('Use localhost or 127.0.0.1 with the server port. Remote addresses are not supported here.')
            settings, message = {'ollama_address': f'http://{self.nx.LOOP}:{port}', 'model_dir': None}, 'Local Ollama source selected.'
        else:
            raise ActionError('Unknown model source.')
        if self.busy:
            raise ActionError('Wait for the current operation to finish.', 409)
        self.nx.update_launcher(self.data, **settings)
        if self.services is not None and getattr(self.services, 'api', None):
            return {'ok': True, 'message': message + ' Takes effect next launch; the running server is unchanged.'}
        if self.services:
            self.services.close()
        self.services, self.provider_port = None, None
        with contextlib.suppress(ActionError):
            self._run('recheck', 'Rechecking components', lambda op: message, cancellable=False)
        return {'ok': True, 'message': message}

    # Images -----------------------------------------------------------------
    def _inspect_image_target(self, target):
        try:
            for relative in ('', 'python_embeded/python.exe', 'ComfyUI/main.py', 'ComfyUI/custom_nodes/ComfyUI-GGUF/nodes.py',
                             *(f'ComfyUI/models/{sub}/{name}' for sub, name, *_ in self.comfy.MODELS)):
                self.nx.local_path_info(target / relative)
            return self.comfy.inspect(target)
        except OSError as error:
            raise ActionError('Choose an accessible local folder, not a link or network location.', 400) from error

    def _image_target(self, folder):
        target = Path(folder)
        if not target.is_absolute():
            raise ActionError('Choose an absolute local folder.')
        if not self._inspect_image_target(target)['portable'] and target.is_dir() and any(target.iterdir()):
            target = target / 'ComfyUI_windows_portable'
        return target

    def _set_comfy(self, folder):
        api = getattr(self.services, 'api', None) if self.services is not None else None
        if api:
            self.nx.call(api, '/api/settings', {'comfy_dir': str(folder)}, method='PUT')
            saved = self.nx.call(api, '/api/settings').get('comfy_dir')
        else:
            self.nx.update_launcher(self.data, comfy_dir=str(folder))
            saved = self.nx.passive_launcher_config(self.data).get('comfy_dir')
        if saved != str(folder):
            raise RuntimeError('NEXUS could not verify the selected ComfyUI folder.')

    def act_images_use(self, params):
        folder = self._text(params, 'folder')
        row = next((r for r in self.images()['rows'] if r['folder'] == folder), None)
        if row is None:
            raise ActionError('That folder is not a detected ComfyUI install. Rescan first.', 404)
        self._set_comfy(folder)
        with contextlib.suppress(ActionError):
            self._run('recheck', 'Rechecking components', lambda op: 'Recheck complete.', cancellable=False)
        return {'ok': True, 'message': f'NEXUS will use {folder} for illustrations.' +
                ('' if row['ready'] else ' Some files are missing; choose Install / complete to add them.')}

    def act_images_plan(self, params):
        target = self._image_target(self._text(params, 'folder'))
        local = bool(params.get('local'))
        state = self._inspect_image_target(target)
        portable = state['portable']
        gpu = self.comfy.describe_gpu(self.hardware or {})
        if local:
            gpu = None if portable else gpu
            if not portable and gpu is None:
                raise ActionError('A fresh portable install needs a detected NVIDIA or AMD GPU. You can complete an existing '
                                  'portable install offline.', 409)
            return {'ok': True, 'target': str(target), 'files': list(self.comfy.offline_filenames(gpu))}
        if portable and state['gguf_node'] and state['ready']:
            return {'ok': True, 'target': str(target), 'mode': 'reuse', 'download_bytes': 0}
        if gpu is None:
            raise ActionError('Automatic setup needs an NVIDIA or AMD GPU. You can still point NEXUS at a ComfyUI '
                              'installed another way.', 409)
        need, free = self.comfy.required_bytes(target, gpu)
        return {'ok': True, 'target': str(target), 'mode': 'download', 'download_bytes': need, 'free_bytes': free, 'gpu': gpu,
                'amd': gpu == 'amd'}

    def act_images_install(self, params):
        target = Path(self._text(params, 'target'))
        mode = params.get('mode')
        if mode not in ('reuse', 'download'):
            raise ActionError('Review the selected folder and confirm its setup first.')
        state = self._inspect_image_target(target)
        if mode == 'reuse':
            if not (state['portable'] and state['gguf_node'] and state['ready']):
                raise ActionError('The selected folder is incomplete. Review it again before installing missing files.', 409)

            def reuse(_op):
                self._set_comfy(target)
                return 'Existing ComfyUI selected. No files downloaded or image rendered.'

            return self._op(self._run('images_install', 'Selecting existing ComfyUI', reuse, component='images',
                                      cancellable=False, params={'target': str(target), 'mode': mode}))
        gpu = self.comfy.describe_gpu(self.hardware or {})
        if gpu is None or not target.is_absolute():
            raise ActionError('Automatic setup needs an NVIDIA or AMD GPU.', 409)
        need, _ = self.comfy.required_bytes(target, gpu)

        def work(op):
            self.comfy.install(target, gpu, self.data / 'downloads' / 'comfyui', op.progress, op.cancel)
            self._set_comfy(target)
            return 'ComfyUI is installed. Start NEXUS, then choose Test image to generate a real picture.'
        return self._op(self._run('images_install', 'Installing ComfyUI', work, component='images',
                                  expected_bytes=need or None, params={'target': str(target), 'mode': mode}))

    def act_images_install_local(self, params):
        target = Path(self._text(params, 'target'))
        source = Path(self._text(params, 'source'))
        if not (target.is_absolute() and source.is_absolute()):
            raise ActionError('Choose absolute local folders.')
        portable = self.comfy.inspect(target)['portable']
        gpu = None if portable else self.comfy.describe_gpu(self.hardware or {})
        if not portable and gpu is None:
            raise ActionError('A fresh portable install needs a detected NVIDIA or AMD GPU.', 409)

        def work(op):
            self.comfy.install(target, gpu, self.data / 'downloads' / 'comfyui', op.progress, op.cancel, local_dir=source)
            self._set_comfy(target)
            return 'Verified local files installed. No download or image render was started.'
        return self._op(self._run('images_install_local', 'Installing ComfyUI from local files', work, component='images',
                                  params={'target': str(target), 'source': str(source)}))

    def act_images_test(self, _params):
        api = getattr(self.services, 'api', None) if self.services is not None else None
        if not api:
            raise ActionError('Start NEXUS with Play first; the test renders through NEXUS itself.', 409)

        def work(op):
            op.progress('Starting ComfyUI and rendering a test picture (the narrator is unloaded meanwhile)…', None)
            result = self.nx.call(api, '/api/images/test', {}, timeout=900)
            return result.get('message', '') + (f' ({result["seconds"]} s, saved to {result["file"]})' if result.get('ok') else '')
        return self._op(self._run('images_test', 'Rendering a test image', work, component='images', cancellable=False))

    # ----- lifecycle -----------------------------------------------------------
    def tick(self):
        """Called by the main loop: react to the reader closing or a service stopping."""
        services = self.services
        if self.session != 'running' or not services:
            return
        desktop = services.children.get('desktop')
        if not desktop:
            return
        if desktop.poll() == 0 and all(p.poll() is None for n, p in services.children.items() if n != 'desktop'):
            self._stop_session('NEXUS closed. Local services were stopped and your adventures are saved.')
            return
        failures = [name for name, process in services.children.items() if process.poll() is not None]
        if failures:
            for name in failures:
                self.last['runtime' if name == 'ollama' else 'app'] = ('Failed', f'{name} stopped; inspect its local log.', '')
            self._stop_session('A local service stopped. Recheck components or review the logs before retrying Play.', 'bad')

    def shutdown(self):
        with self.lock:
            self.stopping = True
            if self.operation and self.operation.state == 'running':
                self.operation.cancel.set()
        worker = self.worker
        if worker and worker.is_alive():
            worker.join()
        stopper = self.stop_thread
        if stopper and stopper.is_alive():
            stopper.join()
        if self.services:
            self.services.close()
            self.services = None


class LauncherServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, controller, ui_dir=UI_DIR):
        super().__init__(('127.0.0.1', 0), LauncherHandler)
        self.controller = controller
        self.ui_dir = Path(ui_dir)
        self.port = self.server_address[1]
        self.origin = f'http://127.0.0.1:{self.port}'
        self.host_header = f'127.0.0.1:{self.port}'
        self.token = secrets.token_urlsafe(32)
        self.cookie_name = f'nexus_launcher_{self.port}'
        self.codes = set()
        self.code_lock = threading.Lock()
        self.bootstrapped = threading.Event()
        self.thread = None

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def new_bootstrap(self):
        code = secrets.token_urlsafe(24)
        with self.code_lock:
            self.codes.add(code)
        return code

    def consume(self, code):
        with self.code_lock:
            match = next((c for c in self.codes if hmac.compare_digest(c.encode(), code.encode())), None)
            if match is None:
                return False
            self.codes.discard(match)
            return True

    def start(self):
        self.thread = threading.Thread(target=self.serve_forever, name='nexus-launcher-http', daemon=True)
        self.thread.start()
        return self

    def stop(self):
        self.shutdown()
        self.server_close()
        if self.thread:
            self.thread.join(3)


class LauncherHandler(BaseHTTPRequestHandler):
    server: LauncherServer
    server_version = 'NEXUSLauncher'
    sys_version = ''

    def log_message(self, format, *args):  # noqa: A002 - stdlib signature
        pass

    def _headers(self, status, content_type, length, extra=()):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(length))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Security-Policy', CSP)
        for key, value in extra:
            self.send_header(key, value)
        self.end_headers()

    def _json(self, status, value):
        body = json.dumps(value, default=str).encode()
        self._headers(status, 'application/json; charset=utf-8', len(body))
        self.wfile.write(body)

    def _deny(self, status=403, message='Forbidden'):
        self._json(status, {'ok': False, 'error': message})

    def _host_ok(self):
        return self.headers.get('Host') == self.server.host_header

    def _cookie_ok(self):
        raw = self.headers.get('Cookie')
        if not raw:
            return False
        jar = http.cookies.SimpleCookie()
        try:
            jar.load(raw)
        except http.cookies.CookieError:
            return False
        morsel = jar.get(self.server.cookie_name)
        return bool(morsel) and hmac.compare_digest(morsel.value.encode(), self.server.token.encode())

    def _site_ok(self, *, require_origin):
        origin = self.headers.get('Origin')
        if origin is None:
            if require_origin:
                return False
        elif origin != self.server.origin:
            return False
        return self.headers.get('Sec-Fetch-Site') in (None, 'same-origin', 'none')

    def do_GET(self):  # noqa: N802 - stdlib name
        if not self._host_ok():
            return self._deny(421, 'Misdirected request')
        url = urllib.parse.urlsplit(self.path)
        if url.path == '/' and url.query:
            query = urllib.parse.parse_qs(url.query, max_num_fields=2)
            code = (query.get('launch') or [''])[0]
            if len(query) == 1 and re.fullmatch(r'[A-Za-z0-9_-]{16,80}', code) and self.server.consume(code):
                self.server.bootstrapped.set()
                cookie = f'{self.server.cookie_name}={self.server.token}; Path=/; HttpOnly; SameSite=Strict'
                self._headers(303, 'text/plain; charset=utf-8', 0, (('Location', '/'), ('Set-Cookie', cookie)))
                return
            return self._deny(403, 'This launcher link has expired. Reopen NEXUS Dungeon from the Start menu.')
        if not self._cookie_ok() or not self._site_ok(require_origin=False):
            return self._deny(403, 'Open NEXUS Dungeon from its Start-menu shortcut.')
        if url.query:
            return self._deny(400, 'Unexpected query')
        if url.path.startswith('/api/'):
            return self._api_get(url.path)
        entry = STATIC.get(url.path)
        if entry is None:
            return self._deny(404, 'Not found')
        try:
            body = (self.server.ui_dir / entry[0]).read_bytes()
        except OSError:
            return self._deny(500, 'Launcher interface files are missing. Repair NEXUS Setup.')
        self._headers(200, entry[1], len(body))
        self.wfile.write(body)

    def _api_get(self, path):
        controller = self.server.controller
        routes = {'/api/state': controller.state, '/api/storage': controller.storage,
                  '/api/diagnostics': controller.diagnostics, '/api/models': controller.models,
                  '/api/images': controller.images}
        route = routes.get(path)
        if route is None:
            return self._deny(404, 'Not found')
        try:
            self._json(200, route())
        except ActionError as error:
            self._json(error.status, {'ok': False, 'error': str(error), 'technical': error.technical})
        except Exception as error:
            friendly, technical = friendly_error(error, 'Reading launcher status')
            self._json(500, {'ok': False, 'error': friendly, 'technical': technical})

    def do_POST(self):  # noqa: N802 - stdlib name
        if not self._host_ok():
            return self._deny(421, 'Misdirected request')
        if not self._cookie_ok() or not self._site_ok(require_origin=True) or self.headers.get('X-NEXUS-Launcher') != '1':
            return self._deny(403, 'Forbidden')
        if not (self.headers.get('Content-Type') or '').startswith('application/json'):
            return self._deny(415, 'JSON required')
        try:
            length = int(self.headers.get('Content-Length') or '0')
        except ValueError:
            length = -1
        if not 0 <= length <= MAX_BODY:
            if MAX_BODY < length <= 1 << 20:
                self.rfile.read(length)  # Drain so the client reliably sees the 413 instead of a reset.
            return self._deny(413, 'Request too large')
        try:
            body = json.loads(self.rfile.read(length) or b'{}')
        except ValueError:
            return self._deny(400, 'Invalid JSON')
        if not isinstance(body, dict):
            return self._deny(400, 'Invalid JSON')
        controller = self.server.controller
        path = urllib.parse.urlsplit(self.path).path
        try:
            if path == '/api/action':
                result = controller.dispatch(body.get('action'), body.get('params') or {})
            elif path == '/api/cancel':
                result = controller.cancel()
            else:
                return self._deny(404, 'Not found')
            self._json(200, result)
        except ActionError as error:
            self._json(error.status, {'ok': False, 'error': str(error), 'technical': error.technical})
        except Exception as error:
            friendly, technical = friendly_error(error, 'That action')
            self._json(500, {'ok': False, 'error': friendly, 'technical': technical})

    def do_PUT(self):  # noqa: N802
        self._deny(405, 'Method not allowed')

    do_DELETE = do_PATCH = do_PUT


# ----- Windows window helpers ---------------------------------------------------
LAUNCHER_TITLE = 'NEXUS Dungeon Launcher'  # Native WinForms caption, also identifies the hidden main HWND.


def _user32():
    user = ct.WinDLL('user32', use_last_error=True)
    user.EnumWindows.argtypes = (ct.c_void_p, w.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (w.HWND, ct.POINTER(w.DWORD))
    user.IsWindowVisible.argtypes = (w.HWND,)
    user.GetWindow.argtypes = (w.HWND, w.UINT)
    user.GetWindow.restype = w.HWND
    user.GetWindowTextW.argtypes = (w.HWND, w.LPWSTR, ct.c_int)
    user.ShowWindowAsync.argtypes = (w.HWND, ct.c_int)
    user.IsIconic.argtypes = (w.HWND,)
    user.SetForegroundWindow.argtypes = (w.HWND,)
    user.PostMessageW.argtypes = (w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    return user


def _windows_for(pid, *, title=None):
    """Find unowned top-level windows; an exact title also admits a hidden window."""
    if os.name != 'nt':
        return []
    user = _user32()
    found = []

    @ct.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, _):
        owner = w.DWORD()
        user.GetWindowThreadProcessId(hwnd, ct.byref(owner))
        if owner.value == pid and not user.GetWindow(hwnd, 4):  # GW_OWNER
            if title is not None:
                text = ct.create_unicode_buffer(len(title) + 2)
                user.GetWindowTextW(hwnd, text, len(text))
                if text.value == title:
                    found.append(hwnd)
            elif user.IsWindowVisible(hwnd):
                found.append(hwnd)
        return True
    user.EnumWindows(visit, 0)
    return found


def hide_window(pid):
    for hwnd in _windows_for(pid, title=LAUNCHER_TITLE):
        _user32().ShowWindowAsync(hwnd, 0)  # SW_HIDE


def restore_window(pid, *, title=None):
    windows = _windows_for(pid, title=title)
    for hwnd in windows:
        user = _user32()
        user.ShowWindowAsync(hwnd, 9 if user.IsIconic(hwnd) else 5)  # SW_RESTORE / SW_SHOW
        user.SetForegroundWindow(hwnd)
    return bool(windows)


def close_window(pid):
    for hwnd in _windows_for(pid, title=LAUNCHER_TITLE):
        _user32().PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE


def web_launcher(nx, data, *, preview=False, host=None, setup_pc=False):
    """Run Launcher 2.0. Returns None when the caller should fall back to the classic Tk launcher."""
    host = Path(host) if host else nx.DESKTOP
    if not host.is_file() or not UI_DIR.joinpath('index.html').is_file():
        return None
    try:
        check = subprocess.run([host, '--check-runtime'], timeout=10, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).returncode
    except (OSError, subprocess.TimeoutExpired):
        check = None
    if check != 0:
        return None  # Missing WebView2: the classic launcher still shows repair guidance.
    data = Path(data)
    fallback = False
    with nx.Instance(data) as lock:
        if not lock.acquired:
            lock.request_activation()
            return 0
        shutdown_file = data / 'stop-request'
        shutdown_file.unlink(missing_ok=True)
        controller = LauncherController(nx, data, preview=preview, setup_pc=setup_pc)
        server = LauncherServer(controller).start()
        job = nx.OwnedJob()
        window = None
        launcher_closed = activation_pending = False
        try:
            url = f'{server.origin}/?launch={server.new_bootstrap()}'
            window = subprocess.Popen([str(host), url, str(data / 'launcher-webview'), '--launcher'],
                                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            job.assign(window)
            controller.start_detect()
            while True:
                if shutdown_file.exists():
                    break
                code = window.poll()
                if code is not None and not launcher_closed:
                    # Losing the launcher window is not a request to stop Play.
                    # Retire its HTTP UI/Job but keep supervising the reader's Job.
                    fallback = code != 0 and not server.bootstrapped.is_set()
                    server.stop()
                    job.close()
                    launcher_closed = True
                controller.tick()
                if launcher_closed and controller.session == 'idle':
                    break
                with contextlib.suppress(queue.Empty):
                    while not launcher_closed:
                        event = controller.events.get_nowait()
                        if event == 'opened':
                            hide_window(window.pid)
                        elif event == 'restore':
                            restore_window(window.pid, title=LAUNCHER_TITLE)
                activation_pending = lock.consume_activation() or activation_pending
                if activation_pending:
                    desktop = controller.active_desktop()
                    if desktop:
                        activation_pending = not restore_window(desktop.pid)
                    elif not launcher_closed:
                        activation_pending = not restore_window(window.pid, title=LAUNCHER_TITLE)
                time.sleep(.15)
        finally:
            controller.shutdown()
            if not launcher_closed:
                server.stop()
                if window is not None and window.poll() is None:
                    close_window(window.pid)
                    try:
                        window.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        window.kill()
                job.close()
            (data / 'instance.json').unlink(missing_ok=True)
            shutdown_file.unlink(missing_ok=True)
    return None if fallback else 0
