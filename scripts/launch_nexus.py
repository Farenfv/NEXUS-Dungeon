"""Conservative Windows launcher and supervisor. Preflight never imports the application.

Normal launch starts only the missing NEXUS services (backend on loopback, the
compiled UI with its fixed /api proxy), opens the browser and then supervises
the children it started: Ctrl+C (or the stop file used by automated smoke
tests) shuts them down cleanly. Production launch starts missing Ollama and loads
the exact installed nexus-orion-story:latest after services are healthy; never
pulls models. Read-only and isolated test runs never start/load Ollama.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser

ROOT = Path(__file__).resolve().parents[1]
PORTS = {'ollama': 11434, 'backend': 8420, 'ui': 5173}
PRODUCTION_PORTS = {8420, 5173}
HEALTH = {'ollama': '/api/version', 'backend': '/api/health', 'ui': '/__nexus_ui_health'}
STRIPPED = {'PYTHONPATH', 'PYTHONHOME', 'NODE_OPTIONS', 'NODE_PATH'}


def child_environment(source=None, *, api_port=8420, ui_port=5173, ui_host='0.0.0.0',
                      data_dir=None, fake_model=False, semantic_model_dir=None):
    """Clean child env: no Python/Node injection, no inherited NEXUS_* test overrides.

    Production defaults are explicit. Isolated runs pass their throwaway data
    directory / fake model explicitly instead of inheriting them by accident.
    """
    env = {k: v for k, v in (os.environ if source is None else source).items()
           if k.upper() not in STRIPPED and not k.upper().startswith('NEXUS_')}
    env.update(NEXUS_API_PORT=str(api_port), NEXUS_UI_PORT=str(ui_port), NEXUS_UI_HOST=ui_host,
               OLLAMA_HOST='127.0.0.1:11434')
    if data_dir is not None:
        env['NEXUS_DB_PATH'] = str(Path(data_dir).resolve() / 'nexus.db')
    if fake_model:
        env['NEXUS_FAKE_MODEL'] = '1'
    if semantic_model_dir is not None:
        env['NEXUS_SEMANTIC_MODEL_DIR'] = str(Path(semantic_model_dir).resolve())
    return env


def service_commands(root=ROOT, *, node='node.exe', ollama='ollama.exe', api_port=8420):
    root = Path(root).resolve()
    return {
        'backend': [str(root / 'backend/venv/Scripts/python.exe'), '-E', '-m', 'uvicorn', 'app.main:app', '--app-dir', str(root / 'backend'), '--host', '127.0.0.1', '--port', str(api_port)],
        'ui': [node, str(root / 'frontend/scripts/serve-ui.mjs')],
        'ollama': [ollama, 'serve'],
    }


def same_path(left, right):
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def classify_service(name, listeners, commands, health, ports=PORTS):
    rows = [r for r in listeners if r['port'] == ports[name]]
    if not rows:
        return 'missing'
    expected = commands[name]
    if len({r['pid'] for r in rows}) != 1:
        return 'conflict'
    for row in rows:
        argv = row.get('argv', [])
        if not argv or argv[1:] != expected[1:]:
            return 'conflict'
        direct = same_path(row.get('exe') or '', expected[0]) and same_path(argv[0], expected[0])
        # A Windows venv python.exe is a redirector: the real listener is the base
        # interpreter named in pyvenv.cfg, whose parent is the exact venv stub.
        base = venv_base_interpreter(expected[0]) if name == 'backend' else None
        redirected = bool(base) and same_path(argv[0], base) and same_path(row.get('parent_exe') or '', expected[0])
        if not (direct or redirected):
            return 'conflict'
        if name != 'ui' and row['address'] not in ('127.0.0.1', '::1'):
            return 'conflict'
    valid = isinstance(health, dict)
    if name == 'backend':
        valid = valid and health.get('status') == 'ok'
    elif name == 'ollama':
        valid = valid and isinstance(health.get('version'), str)
    else:
        dist = Path(commands['ui'][1]).parents[1] / 'dist'
        api_origin = f"http://127.0.0.1:{commands['backend'][-1]}"
        valid = valid and health.get('service') == 'nexus-production-ui' and health.get('pid') == rows[0]['pid'] and same_path(health.get('dist', ''), dist) and health.get('apiOrigin') == api_origin
    return 'owned-healthy' if valid else 'owned-unhealthy'


def venv_base_interpreter(venv_python):
    """Base interpreter a Windows venv redirector launches (pyvenv.cfg `executable`)."""
    cfg = Path(venv_python).parents[1] / 'pyvenv.cfg'
    try:
        for line in cfg.read_text(encoding='utf-8').splitlines():
            key, _, value = line.partition('=')
            if key.strip().lower() == 'executable' and value.strip():
                return value.strip()
    except OSError:
        pass
    return None


def windows_argv(text):
    if not text:
        return []
    count = ctypes.c_int()
    fn = ctypes.windll.shell32.CommandLineToArgvW
    fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    fn.restype = ctypes.POINTER(ctypes.c_wchar_p)
    ptr = fn(text, ctypes.byref(count))
    if not ptr:
        raise OSError('Cannot parse listener command line')
    try:
        return [ptr[i] for i in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.cast(ptr, ctypes.c_void_p))


def listener_snapshot(ports=PORTS):
    if os.name != 'nt':
        raise RuntimeError('Exact listener ownership inspection requires Windows')
    wanted = ','.join(str(int(p)) for p in sorted(set(ports.values())))
    script = ("$ErrorActionPreference='Stop'; $rows=@(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in @(" + wanted + ") } | "
              "ForEach-Object { $p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$_.OwningProcess); $pp=$null; if ($p.ParentProcessId) { $pp=Get-CimInstance Win32_Process -Filter ('ProcessId='+$p.ParentProcessId) }; [pscustomobject]@{port=[int]$_.LocalPort;pid=[int]$_.OwningProcess;address=$_.LocalAddress;exe=$p.ExecutablePath;command=$p.CommandLine;parent_pid=[int]$p.ParentProcessId;parent_exe=$(if ($pp) { $pp.ExecutablePath } else { $null })} }); ConvertTo-Json -InputObject $rows -Compress")
    result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20, env=child_environment())
    if result.returncode:
        raise RuntimeError('Cannot inspect TCP listener ownership; no services will start')
    rows = json.loads(result.stdout.lstrip('\ufeff') or '[]')
    for row in rows:
        row['argv'] = windows_argv(row.pop('command', None))
    return rows


def read_health(name, endpoint=None, ports=PORTS):
    # Explicitly ignore system proxy settings and never follow redirects.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(f'http://127.0.0.1:{ports[name]}{endpoint or HEALTH[name]}', timeout=1.5) as response:
            data = response.read(1_048_577)
            return json.loads(data) if len(data) <= 1_048_576 else None
    except (OSError, ValueError):
        return None


STORY_MODEL = 'nexus-orion-story:latest'
DEFAULT_STORY_CONTEXT = 122880


def post_ollama(payload, *, ports=PORTS):
    """Empty prompt loads residency only; no pulls, proxies or redirects."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    request = urllib.request.Request(
        f"http://127.0.0.1:{ports['ollama']}/api/generate",
        data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    with opener.open(request, timeout=300) as response:
        return json.loads(response.read(1_048_576))


def warm_story_model(*, ports=PORTS):
    tags = read_health('ollama', '/api/tags', ports=ports)
    if not tags or STORY_MODEL not in [m.get('name') for m in tags.get('models', [])]:
        raise RuntimeError(f'{STORY_MODEL} is not verified installed; no pull attempted.')
    # This existing endpoint is ordered most-recently-updated first. Read only
    # context metadata, never fetch story/messages or print any private fields.
    adventures = read_health('backend', '/api/adventures', ports=ports)
    context = adventures[0].get('context_tokens') if isinstance(adventures, list) and adventures else None
    if not isinstance(context, int) or isinstance(context, bool) or not 2048 <= context <= 262144:
        context = DEFAULT_STORY_CONTEXT
        print(f'Model context: saved story metadata unavailable; using default {context} (no saved settings changed).', flush=True)
    else:
        print(f'Model context: preserving latest saved story context {context} (no saved settings changed).', flush=True)
    def loaded():
        state = read_health('ollama', '/api/ps', ports=ports)
        return next((m for m in (state or {}).get('models', [])
                     if m.get('name') == STORY_MODEL and m.get('context_length') == context), None)
    if loaded():
        print(f'Model loaded: {STORY_MODEL}, context_length={context}; already resident, no reload.', flush=True)
        return
    print(f'Loading {STORY_MODEL}, num_ctx={context}, keep_alive=-1 (up to 300s)...', flush=True)
    result = post_ollama({'model': STORY_MODEL, 'prompt': '', 'stream': False,
                          'keep_alive': -1, 'options': {'num_ctx': context}}, ports=ports)
    if not isinstance(result, dict) or result.get('error') or result.get('done') is not True:
        raise RuntimeError('Ollama did not confirm the model load; inspect Ollama logs (no retry/pull).')
    if not loaded():
        raise RuntimeError(f'Ollama /api/ps did not verify {STORY_MODEL} at context_length={context}.')
    print(f'Model loaded: {STORY_MODEL}, context_length={context}; verified via /api/ps, keep_alive=-1 requested.', flush=True)


def installed_commands(root, api_port=8420):
    node = shutil.which('node.exe') or shutil.which('node') or 'node.exe'
    local = Path(os.environ.get('LOCALAPPDATA', '')) / 'Programs/Ollama/ollama.exe'
    ollama = str(local) if local.is_file() else shutil.which('ollama.exe') or 'ollama.exe'
    return service_commands(root, node=node, ollama=ollama, api_port=api_port)


def _pins(path):
    text = path.read_text(encoding='utf-8') if path.is_file() else ''
    return dict(re.findall(r'^([\w.-]+)(?:\[[^\]]+\])?==([^\s;#]+)', text, re.M))


_PROBE = ("import sys,json,importlib.metadata as m; result={};\n"
          "for name in sys.argv[1:]:\n try: result[name]=m.version(name)\n except m.PackageNotFoundError: result[name]=None\n"
          "print(json.dumps({'python':list(sys.version_info[:2]),'packages':result}))")


def semantic_status(root, py, env):
    """Optional subsystem. Uses the app's own dependency-free inspect CLI when present.

    Runs in a child interpreter (cwd=backend) so this launcher process never
    imports `app`. A missing CLI/module is reported as not-checked, not failure.
    """
    module = root / 'backend/app/semantic_recall.py'
    if not module.is_file():
        return 'not-checked', 'Semantic recall module not present in this checkout.'
    try:
        result = subprocess.run([str(py), '-E', '-m', 'app.semantic_recall', '--inspect'], cwd=root / 'backend',
                                capture_output=True, text=True, env=env, timeout=60)
        info = json.loads(result.stdout) if result.stdout.strip() else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        info = None
    if not isinstance(info, dict) or 'status' not in info:
        return 'not-checked', 'Semantic inspect CLI (python -E -m app.semantic_recall --inspect) is unavailable in this checkout; lexical recall remains in use.'
    status = str(info['status'])
    where = info.get('model_dir', '?')
    if status == 'available':
        return 'ok', f'Verified local semantic model at {where}.'
    return status.replace('_', '-'), f'Semantic model {status} at {where}; lexical recall fallback is used. No download was attempted.'


def preflight(root=ROOT, *, inspect_services=True, offline=False, model=None, ports=PORTS,
              env=None, check_ollama=True):
    root = Path(root).resolve()
    commands = installed_commands(root, api_port=ports['backend'])
    env = env if env is not None else child_environment()
    report = {'mode': 'check', 'root': str(root), 'ports': dict(ports), 'services_started': False, 'commands': commands,
              'checks': [], 'services': {}, 'ready': False, 'narration_ready': False}

    def add(name, status, detail, required=True):
        report['checks'].append({'name': name, 'status': status, 'detail': detail, 'required': required})
    py = Path(commands['backend'][0])
    python_ok = False
    if not py.is_file():
        add('python-runtime', 'missing-runtime', 'Create backend/venv using Python 3.12; no interpreter was installed.')
        add('backend-dependencies', 'not-checked', 'Requires the project Python runtime.')
    else:
        pins = _pins(root / 'backend/requirements.txt')
        semantic_pins = _pins(root / 'backend/requirements-semantic.txt')
        try:
            result = subprocess.run([str(py), '-E', '-c', _PROBE, *pins, *semantic_pins], capture_output=True, text=True, env=env, timeout=15)
            info = json.loads(result.stdout)
            python_ok = info['python'] == [3, 12]
            add('python-runtime', 'ok' if python_ok else 'unsupported-runtime', 'Project venv Python ' + '.'.join(map(str, info['python'])) + '; supported: 3.12')
            missing = [f'{n}=={v}' for n, v in pins.items() if info['packages'].get(n) != v]
            add('backend-dependencies', 'missing-dependency' if missing or not pins else 'ok', ', '.join(missing) if missing else ('Pinned runtime metadata present' if pins else 'Missing requirements.txt'))
            if semantic_pins:
                missing = [f'{n}=={v}' for n, v in semantic_pins.items() if info['packages'].get(n) != v]
                add('semantic-dependencies', 'missing-dependency' if missing else 'ok',
                    ('Optional; install explicitly: ' + ', '.join(missing)) if missing else 'Optional semantic CPU packages present (metadata only).', required=False)
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
            add('python-runtime', 'broken-runtime', 'Project Python did not complete the metadata-only probe.')
            add('backend-dependencies', 'not-checked', 'Repair the project runtime first.')
    try:
        result = subprocess.run([commands['ui'][0], '--version'], capture_output=True, text=True, timeout=5, env=env)
        major = int(result.stdout.strip().lstrip('v').split('.')[0])
        add('node-runtime', 'ok' if major >= 22 else 'unsupported-runtime', result.stdout.strip() + '; minimum Node 22')
    except (OSError, ValueError, subprocess.TimeoutExpired):
        add('node-runtime', 'missing-runtime', 'Install Node.js 22 or newer; npm/node_modules are not required to serve the supplied build.')
    add('compiled-ui', 'ok' if (root / 'frontend/dist/index.html').is_file() and (root / 'frontend/scripts/serve-ui.mjs').is_file() else 'missing-build', 'Requires frontend/dist/index.html and scripts/serve-ui.mjs; no build or dependency install is automatic.')
    runtime = root / 'backend/scripts/script-runtime'
    if (runtime / 'package.json').is_file():
        add('script-runtime-dependencies', 'ok' if (runtime / 'node_modules/quickjs-emscripten/package.json').is_file() else 'missing-dependency', 'Story mechanics need `npm ci` in backend/scripts/script-runtime (explicit; no install runs during launch). Without it mechanics are unavailable; narration still works.', required=False)
    if python_ok:
        status, detail = semantic_status(root, py, env)
        add('semantic-model', status, detail, required=False)
    add('ollama-runtime', 'ok' if Path(commands['ollama'][0]).is_file() else 'missing-runtime', 'Ollama is installed separately; the launcher never pulls models.', required=False)
    if inspect_services:
        try:
            rows = listener_snapshot({k: v for k, v in ports.items() if check_ollama or k != 'ollama'})
            for name in ('backend', 'ui'):
                health = None if offline else read_health(name, ports=ports) if any(r['port'] == ports[name] for r in rows) else None
                status = classify_service(name, rows, commands, health, ports)
                report['services'][name] = status
                add(f'{name}-listener', status, 'Exact executable, argv, bind address and read-only health are required for reuse; unknown listeners are never killed.', required=status != 'missing')
            if check_ollama:
                orows = [r for r in rows if r['port'] == ports['ollama']]
                version = None if offline or not orows else read_health('ollama', ports=ports)
                public = any(r['address'] not in ('127.0.0.1', '::1') for r in orows)
                if not orows:
                    status, detail = 'not-running', 'Ollama is not listening on 127.0.0.1:11434. Normal production launch starts it automatically unless --no-start-ollama is passed.'
                elif version and isinstance(version.get('version'), str):
                    status, detail = ('public-bind' if public else 'reachable'), f"Ollama {version['version']} answered on loopback" + ('; WARNING: it is also bound to a non-loopback address.' if public else '.')
                else:
                    status, detail = 'unverified', 'A listener exists on 11434 but its Ollama version endpoint was not read (offline mode or no answer).'
                report['services']['ollama'] = status
                add('ollama-listener', status, detail, required=False)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            add('listener-ownership', 'unverified', str(error))
    else:
        add('listener-ownership', 'not-checked', 'No listener inspection requested.', required=False)
    reachable = report['services'].get('ollama') in ('reachable', 'public-bind')
    tags = read_health('ollama', '/api/tags', ports=ports) if inspect_services and not offline and reachable else None
    names = [x.get('name') for x in (tags or {}).get('models', [])]
    if tags is None:
        add('models', 'not-checked', 'Ollama is offline/unverified or offline mode was requested. No model was loaded/downloaded; selected DB model was not read.', required=False)
    elif model and model not in names:
        add('models', 'missing-model', f'Explicitly requested model is not installed: {model}. No pull was attempted.', required=False)
    elif not names:
        add('models', 'missing-model', 'No local Ollama models installed. Choose/install one explicitly outside the launcher.', required=False)
    else:
        add('models', 'ok' if model else 'selection-unverified', f'{len(names)} local models present; ' + ('explicit requested model is installed.' if model else 'saved model selection was not read or changed.'), required=False)
        report['narration_ready'] = bool(model)
    good = {'ok', 'owned-healthy'}
    report['ready'] = all(c['status'] in good for c in report['checks'] if c['required'])
    return report


def validate_isolation(args):
    """Isolated runs (custom data dir or fake model) may never use production ports."""
    ports = [args.api_port, args.ui_port]
    if len(set(ports)) != 2 or any(not 1024 <= p <= 65535 for p in ports) or 11434 in ports:
        return 'API and UI ports must be distinct unprivileged ports (not 11434).'
    isolated = args.data_dir is not None or args.fake_model or args.semantic_model_dir is not None
    if isolated and PRODUCTION_PORTS & set(ports):
        return '--data-dir/--fake-model/--semantic-model-dir require non-production ports (not 8420/5173).'
    if not isolated and set(ports) != PRODUCTION_PORTS:
        return 'Alternate ports require --data-dir so a test instance never opens your real stories.'
    if args.start_ollama and isolated:
        return '--start-ollama is not allowed for isolated test instances.'
    return None


def _spawn(command, cwd, env):
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0
    return subprocess.Popen(command, cwd=cwd, env=env, creationflags=flags)


def stop_children(started, timeout=20.0):
    """Stop only processes this launcher started: graceful Ctrl+Break, then terminate."""
    outcome = {}
    for name, child in reversed(started):
        if child.poll() is not None:
            outcome[name] = f'already exited ({child.returncode})'
            continue
        method = 'graceful'
        try:
            child.send_signal(signal.CTRL_BREAK_EVENT if os.name == 'nt' else signal.SIGINT)
        except (OSError, ValueError):
            method = 'terminate'
        try:
            child.wait(timeout=timeout if method == 'graceful' else 0.1)
        except subprocess.TimeoutExpired:
            method = 'terminate'
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=10)
        outcome[name] = f'{method} (exit {child.returncode})'
        print(f'{name}: stopped, {outcome[name]}', flush=True)
    return outcome


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--check', action='store_true', help='Read-only preflight; no application import/start/migration')
    parser.add_argument('--dry-run', action='store_true', help='Alias of --check, including exact commands')
    parser.add_argument('--offline', action='store_true', help='Do not contact any HTTP service; implies --check')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--model', help='Optionally verify an exact installed Ollama model; never selects or pulls it')
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--start-ollama', action='store_true', default=None, help='Start missing installed Ollama (production default; never pulls models)')
    parser.add_argument('--no-start-ollama', dest='start_ollama', action='store_false', default=None, help='Do not start missing Ollama')
    parser.add_argument('--no-warm-model', action='store_true', help='Skip automatic story-model residency load')
    parser.add_argument('--no-ollama-check', action='store_true', help='Do not inspect or contact port 11434 at all')
    parser.add_argument('--ui-host', choices=['0.0.0.0', '127.0.0.1'], default='0.0.0.0', help='UI bind; default trusted-home-LAN 0.0.0.0')
    iso = parser.add_argument_group('isolated test instance (never production ports or data)')
    iso.add_argument('--api-port', type=int, default=8420)
    iso.add_argument('--ui-port', type=int, default=5173)
    iso.add_argument('--data-dir', type=Path, help='Throwaway data directory (NEXUS_DB_PATH=<dir>/nexus.db)')
    iso.add_argument('--fake-model', action='store_true', help='Deterministic fake narrator (no Ollama/GPU)')
    iso.add_argument('--semantic-model-dir', type=Path, help='Alternate semantic model directory to inspect/use')
    iso.add_argument('--stop-file', type=Path, help='Shut down cleanly when this file appears (automation)')
    iso.add_argument('--health-timeout', type=float, default=60.0)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    problem = validate_isolation(args)
    if problem:
        print(f'Invalid launch options: {problem}', file=sys.stderr)
        return 2
    ports = {'ollama': 11434, 'backend': args.api_port, 'ui': args.ui_port}
    env = child_environment(api_port=args.api_port, ui_port=args.ui_port, ui_host=args.ui_host,
                            data_dir=args.data_dir, fake_model=args.fake_model, semantic_model_dir=args.semantic_model_dir)
    report = preflight(offline=args.offline, model=args.model, ports=ports, env=env, check_ollama=not args.no_ollama_check)
    checking = args.check or args.dry_run or args.offline
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print('NEXUS Dungeon: read-only preflight' if checking else 'NEXUS Dungeon: launch preflight')
        for check in report['checks']:
            print(f"[{check['status']}] {check['name']}: {check['detail']}" + ('' if check['required'] else ' (optional)'))
        print(f"UI: {args.ui_host}:{args.ui_port} (trusted home LAN when 0.0.0.0). Backend 127.0.0.1:{args.api_port} and Ollama 127.0.0.1:11434 stay loopback. No downloads, settings or firewall changes.")
    sys.stdout.flush()
    if checking:
        return 0 if report['ready'] else 2
    if not report['ready']:
        print('Launch blocked. Resolve the listed prerequisite/ownership issue; nothing was started.', file=sys.stderr)
        return 2
    if args.data_dir is not None:
        args.data_dir.mkdir(parents=True, exist_ok=True)
    commands = report['commands']
    started = []
    isolated = args.data_dir is not None or args.fake_model or args.semantic_model_dir is not None
    start_ollama = args.start_ollama is not False and not isolated and not args.no_ollama_check
    order = (['ollama'] if start_ollama and report['services'].get('ollama') == 'not-running' else []) + ['backend', 'ui']
    inspection_ports = {k: v for k, v in ports.items() if not args.no_ollama_check or k != 'ollama'}
    try:
        for name in order:
            # Inspect again immediately before every spawn. A racing unknown owner
            # blocks this launch rather than being killed or silently reused.
            status = classify_service(name, listener_snapshot(inspection_ports), commands, read_health(name, ports=ports), ports)
            if status == 'owned-healthy':
                print(f'{name}: reusing exact healthy owner', flush=True)
                continue
            if status != 'missing':
                print(f'{name}: {status}; not restarted or killed', file=sys.stderr)
                stop_children(started)
                return 2
            cwd = ROOT / 'backend' if name == 'backend' else ROOT / 'frontend' if name == 'ui' else ROOT
            child = _spawn(commands[name], cwd, env)
            started.append((name, child))
            print(f'{name}: started PID {child.pid}', flush=True)
            deadline = time.monotonic() + args.health_timeout
            while time.monotonic() < deadline and child.poll() is None:
                if read_health(name, ports=ports) is not None:
                    status = classify_service(name, listener_snapshot(inspection_ports), commands, read_health(name, ports=ports), ports)
                    if status in ('owned-healthy', 'conflict'):
                        break
                time.sleep(0.5)
            if status != 'owned-healthy':
                print(f'{name}: did not verify healthy ({status}); stopping only the services this launcher started.', file=sys.stderr)
                stop_children(started)
                return 2
            print(f'{name}: healthy on port {ports[name]}', flush=True)
    except KeyboardInterrupt:
        stop_children(started)
        return 130
    isolated = args.data_dir is not None or args.fake_model or args.semantic_model_dir is not None
    if not isolated and not args.no_ollama_check and not args.no_warm_model:
        try:
            warm_story_model(ports=ports)
        except (OSError, ValueError, RuntimeError) as error:
            print(f'Model load FAILED: {error}', file=sys.stderr, flush=True)
            stop_children(started)
            return 2
    url = f'http://127.0.0.1:{args.ui_port}/'
    print(f'Ready: {url}' + (f' ; phone: http://<this-PC-private-LAN-IP>:{args.ui_port}/' if args.ui_host == '0.0.0.0' else ''), flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    if not started:
        print('All services were already running and were left alone.', flush=True)
        return 0
    print('Press Ctrl+C in this window to stop the services started by this launcher.', flush=True)
    try:
        while True:
            exited = [(n, c) for n, c in started if c.poll() is not None]
            if exited:
                for n, c in exited:
                    print(f'{n}: exited unexpectedly with code {c.returncode}; stopping the rest.', file=sys.stderr)
                stop_children(started)
                return 1
            if args.stop_file is not None and args.stop_file.exists():
                print('Stop requested; shutting down.', flush=True)
                break
            time.sleep(0.5)
    except KeyboardInterrupt:
        print('Ctrl+C received; shutting down.', flush=True)
    stop_children(started)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
