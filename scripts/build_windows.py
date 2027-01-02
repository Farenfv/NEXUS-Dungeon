"""Assemble a per-user Windows x64 installer from a clean, allowlisted staging tree."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tarfile import open as open_tar
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
PYTHON = '3.13.17'
NODE = '24.22.3'
INNO = '7.1.1'
PYTHON_MSIS = {
    'core': '592af28b25b8142111b3600c82792f778ffb522b12768170a205fb90e40c72e8',
    'exe': '985e3ce8b3f0a432fdadfa5aacac506635816c5d24a36fd6222b9e390da279d5',
    'lib': '7d047ae8b57857e33c3827fe77b052297e61bdab6b3fd4fecd343c3c30e3a8ff',
    'tcltk': 'ae3e5f9dd998b36d14655cd3444d0af906c1849c60aee40994eeb1e460a3cabf',
}
TCL_LICENSE = ('https://raw.githubusercontent.com/tcltk/tcl/core-8-6-15/license.terms',
               'c0a69a2bfd757361ec7e6143973b103c90409316b49e9c88db26ad6388e79f16')
VOICE_WHEELS = (
    ('sherpa_onnx-2.0.3-cp313-cp313-win_amd64.whl',
     'd0/fd/7d0cc54be0e809019745739cef60e1967c3b9db78ee44f31bbdd3c018ae2',
     '472329ad2f8ca5e2d0e517cba279d61c86c23729060920abe6a5816fb6e50fab'),
    ('sherpa_onnx_core-2.0.3-py3-none-win_amd64.whl',
     '86/60/267823e104a5856b38601784ae6ca388cd00f219b49c8e78de380ceb63b0',
     '798ba3803b6461bac9eca5a7f3927f04e7a54173155e3f0479e6abd89bb4bc59'),
)
VOICE_ORT = 'onnxruntime-win-x64-MT-Release-1.28.2'
VOICE_ORT_ARCHIVE_SHA = 'cd7f757f7a38ce14238bc9198bee197a9430b42ec3ecadea3408dd2e832eb02e'
VOICE_ORT_DLL_SHA = '7f66f939a881baf4f46a2216496798edf4a1429878b646d12674aa62f27d8a25'
NODE_ZIP = f'node-v{NODE}-win-x64'
NODE_SHA256 = 'e612af99f626ab415ea225af6bce5c971feb448cb5cae250bb1c3fa50c5f7d9f'
INNO_SHA256 = '8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0'
EXE_NAME = 'NEXUS-Dungeon-Setup'
LAUNCHER = 'scripts/installed_nexus.py'
LAUNCHER_WEB_FILES = ('scripts/launcher_web.py', 'scripts/recommended_setup.py', 'scripts/launcher_ui/index.html',
                      'scripts/launcher_ui/launcher.css', 'scripts/launcher_ui/launcher.js',
                      'scripts/launcher_ui/nexus-mark.svg')
WEBVIEW = '1.0.3537.50'
WEBVIEW_SHA256 = '5ea526bbd728adda0da4d31219267e96460494a427e4894c4e09d9f320f4b9aa'
MECHANICS = 'backend/scripts/script-runtime'
SEMANTIC_LOCK = 'backend/requirements-semantic-windows.txt'
SOURCE_FILES = ('backend/requirements.txt', SEMANTIC_LOCK, 'backend/app/main.py',
                'frontend/scripts/serve-ui.mjs', f'{MECHANICS}/worker.mjs',
                f'{MECHANICS}/package.json', f'{MECHANICS}/package-lock.json')
UI_FILES = ('index.html', 'package.json', 'package-lock.json', 'vite.config.ts',
            'tsconfig.json', 'tsconfig.app.json', 'tsconfig.node.json')
ASSETS = {'.html', '.js', '.css', '.svg', '.png', '.jpg', '.jpeg', '.webp', '.ico',
          '.woff', '.woff2', '.ttf', '.webmanifest', '.avif'}
DENY_DIRS = {'data', 'backups', 'models', 'tokens', 'secrets', 'credentials', 'fixtures',
             'cache', '__pycache__', 'venv', 'node_modules', 'tests', 'e2e', 'evidence', 'shots'}


def reparse(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def copy_file(src: Path, dest: Path) -> None:
    if not src.is_file() or reparse(src):
        raise FileNotFoundError(f'Missing or linked build input: {src}')
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dest)


def copy_tree(src: Path, dest: Path, extensions: set[str]) -> None:
    if not src.is_dir() or reparse(src):
        raise FileNotFoundError(f'Missing or linked source directory: {src}')
    for directory, dirs, files in os.walk(src):
        base = Path(directory)
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d.lower() not in DENY_DIRS
                         and not reparse(base / d))
        for name in sorted(files):
            file = base / name
            lower = name.lower()
            if (name.startswith('.') or lower.startswith('test_') or file.stem.lower().endswith('_test')
                    or '.test.' in lower or '.spec.' in lower or file.suffix.lower() not in extensions
                    or reparse(file)):
                continue
            copy_file(file, dest / file.relative_to(src))


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def make_build_info(root: Path, names, version: str, *, local_test: bool,
                    now: datetime | None = None) -> dict:
    # Hash the frozen, reviewed build inputs, not HEAD of the owner's dirty checkout.
    inventory = [(name, sha256(root / name)) for name in sorted(set(names))]
    digest = hashlib.sha256(json.dumps(inventory, separators=(',', ':')).encode('ascii')).hexdigest()
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return {'version': version, 'build_id': f'{now:%Y%m%dT%H%M%S%fZ}-{digest[:12]}',
            'source_revision': None, 'source_digest': digest,
            'built_at': now.isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'channel': 'local-test' if local_test else 'release'}


def write_build_info(payload: Path, info: dict) -> None:
    with (payload / 'build-info.json').open('x', encoding='utf-8', newline='\n') as stream:
        json.dump(info, stream, indent=2)
        stream.write('\n')


def stage_launcher_web(root: Path, payload: Path) -> None:
    for rel in LAUNCHER_WEB_FILES:
        copy_file(root / rel, payload / rel)


def download(cache: Path, name: str, url: str, digest: str) -> Path:
    dest = cache / name
    if dest.exists():
        if sha256(dest) != digest:
            raise ValueError(f'Download cache hash mismatch; remove {dest} and retry')
        return dest
    print(f'Downloading {url}', flush=True)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
        partial = Path(stream.name)
        try:
            with urlopen(url, timeout=60) as response:
                shutil.copyfileobj(response, stream)
        except BaseException:
            stream.close()
            partial.unlink()
            raise
    try:
        if sha256(partial) != digest:
            raise ValueError(f'Download hash mismatch: {url}')
        # Another build may have downloaded the same verified artifact.
        os.replace(partial, dest)
        return dest
    finally:
        partial.unlink(missing_ok=True)


def build_env(scratch: Path) -> dict[str, str]:
    temp = scratch / 'temp'
    temp.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(('PYTHON', 'PIP_', 'NPM_CONFIG_', 'TCL_', 'TK_'))
           and k.upper() not in {'NODE_OPTIONS', 'NODE_PATH', 'NODE_ENV'}}
    for config in ('npm-user.rc', 'npm-global.rc'):
        (temp / config).touch()
    env.update(SystemRoot=os.environ.get('SystemRoot') or os.environ['WINDIR'], TEMP=str(temp), TMP=str(temp), TMPDIR=str(temp), PIP_CONFIG_FILE=os.devnull,
               NPM_CONFIG_USERCONFIG=str(temp / 'npm-user.rc'), NPM_CONFIG_GLOBALCONFIG=str(temp / 'npm-global.rc'),
               NPM_CONFIG_CACHE=str(scratch / 'npm-cache'))
    return env


def run(args, env, *, cwd=None, timeout=300) -> None:
    subprocess.run([str(a) for a in args], cwd=cwd, env=env, timeout=timeout, check=True)


def provision_inno(cache: Path, scratch: Path, env) -> Path:
    # Reusing an explicitly supplied ISCC.exe avoids installing the tool every build.
    url = f'https://github.com/jrsoftware/issrc/releases/download/is-{INNO.replace(".", "_")}/'
    name = f'innosetup-{INNO}-x64.exe'
    setup = download(cache, name, url + name, INNO_SHA256)
    tool = scratch / 'inno'
    run([setup, '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER',
         '/NOICONS', '/TASKS=', f'/DIR={tool}', f'/LOG={scratch / "inno-install.log"}'], env, timeout=120)
    return tool / 'ISCC.exe'


def install_semantic_runtime(python: Path, lock: Path, env) -> None:
    if not lock.is_file():
        raise FileNotFoundError(lock)
    # Build-time only: the installed launcher never invokes pip. The optional
    # embedding model is acquired separately after the user confirms setup.
    run([python, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'install',
         '--no-cache-dir', '--no-compile', '--no-warn-script-location', '--only-binary=:all:',
         '--require-hashes', '--no-deps', '--index-url=https://pypi.org/simple', '-r', lock], env)


def verify_semantic_runtime(python: Path, env) -> None:
    # Both engines ship native ONNX DLLs. Each load order gets a fresh process.
    for first, second in (('onnxruntime', 'sherpa_onnx'), ('sherpa_onnx', 'onnxruntime')):
        run([python, '-I', '-B', '-c',
             f'import {first}; import {second}; import numpy, tokenizers; '
             'assert "CPUExecutionProvider" in onnxruntime.get_available_providers(); '
             'assert sherpa_onnx.OfflineTts and tokenizers.Tokenizer; '
             'print("Semantic CPU", onnxruntime.__version__, "Tokenizers", tokenizers.__version__, "NumPy", numpy.__version__)'],
            env, timeout=45)


def provision_python(cache: Path, scratch: Path, runtime: Path, requirements: Path, env) -> None:
    # The PSF NuGet archive omits Tcl/Tk. Extract the full official distribution's
    # release MSIs as administrative images; never install/register CPython globally.
    msi_image = scratch / 'python-image'
    msiexec = Path(env['SystemRoot']) / 'System32/msiexec.exe'
    for part, digest in PYTHON_MSIS.items():
        url = f'https://www.python.org/ftp/python/{PYTHON}/amd64/{part}.msi'
        msi = download(cache, f'python-{PYTHON}-amd64-{part}.msi', url, digest)
        run([msiexec, '/a', msi, '/qn', '/norestart', f'TARGETDIR={msi_image}',
             '/l*v', scratch / f'python-{part}.log'], env, timeout=120)
    shutil.copytree(msi_image, runtime, ignore=shutil.ignore_patterns('*.msi', '*.pdb', '*.lib', 'libs'))
    python = runtime / 'python.exe'
    run([python, '-I', '-B', '-m', 'ensurepip', '--default-pip'], env)
    run([python, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'install',
         '--no-cache-dir', '--no-compile', '--no-warn-script-location', '--only-binary=:all:',
         '--index-url=https://pypi.org/simple', '-r', requirements], env)
    wheels = [download(cache, name, f'https://files.pythonhosted.org/packages/{prefix}/{name}', digest)
              for name, prefix, digest in VOICE_WHEELS]
    run([python, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'install',
         '--no-index', '--no-deps', '--no-compile', *wheels], env)
    install_semantic_runtime(python, requirements.with_name(Path(SEMANTIC_LOCK).name), env)
    run([python, '-I', '-B', '-m', 'pip', '--isolated', '--disable-pip-version-check', 'check'], env)
    # Windows pip console wrappers hardcode the build machine's path.
    shutil.rmtree(runtime / 'Scripts')
    for path in (runtime / 'Lib').rglob('__pycache__'):
        shutil.rmtree(path)
    run([python, '-I', '-B', '-c',
         'import sqlite3, ssl, tkinter, fastapi, uvicorn, sqlalchemy, pydantic, aiosqlite, httpx; '
         'root = tkinter.Tk(); root.withdraw(); '
         'print("Bundled Tk", root.tk.call("package", "present", "Tk"), "FastAPI", fastapi.__version__); '
         'root.destroy()'], env)
    verify_semantic_runtime(python, env)
    if not (runtime / 'pythonw.exe').is_file():
        raise FileNotFoundError('Bundled pythonw.exe is missing')


def provision_node(cache: Path, scratch: Path, runtime: Path) -> tuple[Path, Path]:
    archive = download(cache, NODE_ZIP + '.zip', f'https://nodejs.org/dist/v{NODE}/{NODE_ZIP}.zip', NODE_SHA256)
    with ZipFile(archive) as zip_file:
        for member in zip_file.namelist():
            relative = member.removeprefix(NODE_ZIP + '/')
            if relative in {'node.exe', 'LICENSE'} or (relative.startswith('node_modules/npm/')
                                                        and not member.endswith('/')):
                base = runtime if relative in {'node.exe', 'LICENSE'} else scratch / 'node-tools'
                target = base / relative
                if not target.resolve().is_relative_to(base.resolve()):
                    raise ValueError(f'Invalid Node archive path: {member}')
                target.parent.mkdir(parents=True, exist_ok=True)
                with zip_file.open(member) as source, target.open('wb') as dest:
                    shutil.copyfileobj(source, dest)
    return runtime / 'node.exe', scratch / 'node-tools/node_modules/npm/bin/npm-cli.js'


def npm_notices(package: Path, output: Path) -> None:
    lock = json.loads((package / 'package-lock.json').read_text(encoding='utf-8'))
    with output.open('w', encoding='utf-8', newline='\n') as stream:
        for rel, metadata in sorted(lock['packages'].items()):
            if not rel.startswith('node_modules/') or metadata.get('dev'):
                continue
            directory = package / rel
            if not (directory / 'package.json').is_file():
                continue  # OS-specific optional dependency not installed on this host.
            texts = sorted(p for p in directory.iterdir() if p.is_file() and
                           re.match(r'^(licen[cs]e|notice|copying)([._-]|$)', p.name, re.I))
            license_id = metadata.get('license', 'not declared')
            print(f'\n=== {rel} {metadata.get("version", "")} ({license_id}) ===', file=stream)
            if not texts:
                print('No standalone license file was supplied by this package; review upstream.', file=stream)
            for p in texts:
                print(p.read_text(encoding='utf-8', errors='replace'), file=stream)


def stage_desktop(root: Path, payload: Path, cache: Path, env) -> None:
    desktop = payload / 'desktop'
    desktop.mkdir()
    name = f'webview2-{WEBVIEW}.nupkg'
    url = f'https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/{WEBVIEW}/microsoft.web.webview2.{WEBVIEW}.nupkg'
    sdk = download(cache, name, url, WEBVIEW_SHA256)
    libraries = ['Microsoft.Web.WebView2.Core.dll', 'Microsoft.Web.WebView2.WinForms.dll']
    with ZipFile(sdk) as archive:
        for member in [*(f'lib/net462/{name}' for name in libraries),
                       'runtimes/win-x64/native/WebView2Loader.dll']:
            (desktop / Path(member).name).write_bytes(archive.read(member))
        (payload / 'notices' / 'WebView2-SDK.txt').write_bytes(archive.read('LICENSE.txt'))
    bootstrap_name = 'MicrosoftEdgeWebview2Setup.exe'
    bootstrap_url = ('https://msedge.sf.dl.delivery.mp.microsoft.com/filestreamingservice/files/'
                     'cc1101bc-3d8a-4c67-8678-b753ccdc08ad/' + bootstrap_name)
    bootstrap_hash = 'fc2972da71d43e0c57b8d85a5cb9b200ed221f723cf43052d08ca722eb0bb22e'
    copy_file(download(cache, bootstrap_name, bootstrap_url, bootstrap_hash), desktop / bootstrap_name)
    icon = root / 'installer/Nexus.ico'
    copy_file(icon, desktop / 'Nexus.ico')
    compiler = Path(env['SystemRoot']) / 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
    run([compiler, '/nologo', '/target:winexe', '/platform:x64', '/optimize+',
         '/out:' + str(desktop / 'NEXUS-Dungeon.exe'), '/win32icon:' + str(icon),
         '/reference:System.Windows.Forms.dll', '/reference:System.Drawing.dll',
         *('/reference:' + str(desktop / name) for name in libraries),
         root / 'installer/NexusDesktop.cs'], env)
    run([compiler, '/nologo', '/target:exe', '/platform:x64', '/optimize+',
         '/out:' + str(desktop / 'NEXUS-Phone-Link.exe'), '/win32icon:' + str(icon),
         '/reference:System.Web.Extensions.dll', root / 'mobile/pc/PhoneLink.cs'], env)


def prepare_distribution_payload(payload: Path) -> None:
    """Audit the fresh installer staging tree, then trim non-runtime debug files.

    This is a layout gate, not a substitute for scanning payload contents and
    inspecting the files actually installed by a release candidate.
    """
    allowed_dirs = {'backend', 'frontend', 'scripts', 'runtime', 'desktop', 'notices'}
    allowed_top = {'license', 'license.md', 'license.txt', 'notice', 'build-info.json'}
    first_party = {LAUNCHER.casefold(), LAUNCHER.casefold() + 'c', *(name.casefold() for name in (*SOURCE_FILES, *LAUNCHER_WEB_FILES)),
                   'scripts/windows_assets.json', 'scripts/windows_provision.py', 'scripts/comfy_setup.py',
                   'backend/scripts/configure_narrator.py'}
    allowed_subtrees = ('backend/app/', f'{MECHANICS}/', 'frontend/dist/', 'runtime/', 'desktop/', 'notices/')
    debug_suffixes = {'.map', '.pdb', '.dbg', '.tsbuildinfo'}
    omit = []

    def fail(error):
        raise error

    for folder, directories, files in os.walk(payload, followlinks=False, onerror=fail):
        for name in (*directories, *files):
            path = Path(folder) / name
            rel = path.relative_to(payload).as_posix()
            key, part = rel.casefold(), name.casefold()
            if path.is_symlink() or path.is_junction():
                raise ValueError(f'Non-distribution file (link): {rel}')
            if (part in {'.git', '.env'} or part.startswith('.env.') or
                    path.suffix.casefold() in {'.db', '.sqlite', '.sqlite3', '.dmp', '.gguf', '.safetensors'}):
                raise ValueError(f'Non-distribution file: {rel}')
            if name in directories:
                if '/' not in key and key not in allowed_dirs:
                    raise ValueError(f'Non-distribution file: {rel}')
                continue
            if key not in first_party and key not in allowed_top and not key.startswith(allowed_subtrees):
                raise ValueError(f'Non-distribution file: {rel}')
            # pip's direct_url.json records the build PC's folder path, including the user name.
            if path.suffix.casefold() in debug_suffixes or part == 'direct_url.json':
                omit.append(path)
    # Do not modify any file if the audit discovers a private path.
    for path in omit:
        path.unlink()


def compile_legacy_launcher(python: Path, payload: Path, env) -> None:
    """Pinned shortcuts from versions before the open-source release start installed_nexus.pyc."""
    run([python, '-I', '-B', '-c',
         'import py_compile, sys; py_compile.compile(sys.argv[1], cfile=sys.argv[1] + "c", dfile=sys.argv[2], doraise=True, '
         'invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)', payload / LAUNCHER, LAUNCHER], env)


def stage_payload(root: Path, scratch: Path, cache: Path, launcher: Path, iscc: Path, env) -> Path:
    """Build from source. Only the separate smoke harness supplies a fixture launcher."""
    payload = scratch / 'payload'
    payload.mkdir()
    for rel in SOURCE_FILES:
        copy_file(root / rel, payload / rel)
    copy_file(launcher, payload / LAUNCHER)
    stage_launcher_web(root, payload)
    for rel in ('scripts/windows_assets.json', 'scripts/windows_provision.py', 'scripts/comfy_setup.py'):
        copy_file(root / rel, payload / rel)
    copy_tree(root / 'backend/app', payload / 'backend/app', {'.py'})
    for rel in ('backend/scripts/configure_narrator.py', 'LICENSE', 'LICENSE.md', 'LICENSE.txt', 'NOTICE'):
        if (root / rel).is_file():
            copy_file(root / rel, payload / rel)

    provision_python(cache, scratch, payload / 'runtime/python', payload / 'backend/requirements.txt', env)
    compile_legacy_launcher(payload / 'runtime/python/python.exe', payload, env)
    node, npm = provision_node(cache, scratch, payload / 'runtime/node')
    node_env = dict(env, PATH=str(node.parent) + os.pathsep + env.get('PATH', ''))
    run([node, '--version'], node_env)
    common = [node, npm, 'ci', '--ignore-scripts', '--no-audit', '--no-fund']
    ui = scratch / 'ui'
    for rel in UI_FILES:
        copy_file(root / 'frontend' / rel, ui / rel)
    copy_tree(root / 'frontend/src', ui / 'src', ASSETS | {'.tsx', '.ts', '.json', '.mjs'})
    copy_tree(root / 'frontend/public', ui / 'public', ASSETS)
    run([*common, '--include=dev'], node_env, cwd=ui)
    # The repo's npm build also typechecks Playwright specs. Release only the app
    # and Vite config; never copy E2E specs, test data or an existing repo dist.
    run([node, ui / 'node_modules/typescript/bin/tsc', '-b'], node_env, cwd=ui)
    run([node, ui / 'node_modules/vite/bin/vite.js', 'build'], node_env, cwd=ui)
    copy_tree(ui / 'dist', payload / 'frontend/dist', ASSETS)
    if not (payload / 'frontend/dist/index.html').is_file():
        raise FileNotFoundError('The frontend build did not produce dist/index.html')
    mechanics = payload / MECHANICS
    run([*common, '--omit=dev', '--bin-links=false'], node_env, cwd=mechanics)
    run([node, '--input-type=module', '-e',
         'import { getQuickJS } from "quickjs-emscripten"; const vm = (await getQuickJS()).newContext(); '
         'const value = vm.unwrapResult(vm.evalCode("40 + 2")); '
         'if (vm.getNumber(value) !== 42) throw Error("QuickJS result mismatch"); '
         'value.dispose(); vm.dispose(); console.log("Bundled QuickJS OK");'], node_env, cwd=mechanics)

    notices = payload / 'notices'
    notices.mkdir()
    stage_desktop(root, payload, cache, env)
    copy_file(download(cache, 'tcl-8.6.15-license.terms', *TCL_LICENSE), notices / 'Tcl.txt')
    copy_file(runtime_license(iscc), notices / 'Inno-Setup.txt')
    dll = payload / 'runtime/python/Lib/site-packages/sherpa_onnx/lib/onnxruntime.dll'
    if sha256(dll) != VOICE_ORT_DLL_SHA:
        raise ValueError('Bundled ONNX Runtime does not match the pinned notice package')
    ort = download(cache, VOICE_ORT + '.tar.bz2',
                   f'https://github.com/csukuangfj/onnxruntime-libs/releases/download/v1.28.2/{VOICE_ORT}.tar.bz2',
                   VOICE_ORT_ARCHIVE_SHA)
    with open_tar(ort, 'r:bz2') as archive:
        for name in ('LICENSE', 'ThirdPartyNotices.txt'):
            src = archive.extractfile(f'{VOICE_ORT}/{name}')
            if src is None:
                raise ValueError(f'Expected regular ONNX Runtime notice: {name}')
            with src, (notices / f'ONNXRuntime-{name}.txt').open('xb') as dst:
                shutil.copyfileobj(src, dst)
    npm_notices(ui, notices / 'Frontend-npm.txt')
    npm_notices(mechanics, notices / 'Mechanics-npm.txt')
    copy_file(root / 'installer/THIRD-PARTY-NOTICES.txt', notices / 'README.txt')
    prepare_distribution_payload(payload)
    return payload


def runtime_license(iscc: Path) -> Path:
    return iscc.parent / 'license.txt'


def compile_installer(root: Path, payload: Path, output: Path, version: str, iscc: Path, env,
                      *, basename: str = EXE_NAME, fixture_defines: tuple[str, ...] = ()) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    defines = list(fixture_defines)
    metadata = payload / 'build-info.json'
    if metadata.is_file():
        build_id = json.loads(metadata.read_text(encoding='utf-8'))['build_id']
        if not re.fullmatch(r'[0-9]{8}T[0-9]{12}Z-[0-9a-f]{12}', build_id):
            raise ValueError('Invalid package build identifier')
        defines.append(f'/DBuildId={build_id}')
    run([iscc, '/Qp', f'/O{output}', f'/F{basename}', f'/DPayloadDir={payload}',
          f'/DProductVersion={version}', *defines, root / 'installer/NEXUS-Dungeon.iss'], env,
        cwd=output, timeout=600)
    exe = output / (basename + '.exe')
    with exe.open('rb') as stream:
        if stream.read(2) != b'MZ':
            raise ValueError(f'ISCC did not produce a Windows PE executable: {exe}')
    return exe


def installer_profile(local_test: bool) -> tuple[str, tuple[str, ...]]:
    if local_test:
        return 'NEXUS-Dungeon-Local-Test-Setup', ('/DLocalTest=1',)
    return EXE_NAME, ()


def build(root: Path, work: Path, output: Path, version: str, iscc: Path | None, *, local_test: bool = False) -> Path:
    root, work, output = (p.resolve() for p in (root, work, output))
    launcher = root / LAUNCHER
    for rel in (LAUNCHER, *SOURCE_FILES):
        path = root / rel
        if not path.is_file() or path.resolve() != path:
            raise FileNotFoundError(f'Missing or linked build input: {path}')
    if os.name != 'nt':
        raise RuntimeError('Build requires x64 Windows')
    if not re.fullmatch(r'[0-9]{1,5}(?:\.[0-9]{1,5}){1,3}', version):
        raise ValueError('Use a numeric Windows version such as 1.0.0')
    if any(p.is_relative_to(root) for p in (work, output)):
        raise ValueError('Work and output must be outside the repo')
    basename, defines = installer_profile(local_test)
    exe = output / (basename + '.exe')
    checksum = exe.with_suffix('.exe.sha256')
    if exe.exists() or checksum.exists():
        raise FileExistsError(f'Refusing to overwrite {exe} or its checksum')
    work.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix='build-', dir=work))
    print(f'Build staging and logs: {scratch}', flush=True)
    from export_source import plan_export, write_export
    plan = plan_export(root)
    source = scratch / 'source'
    write_export(root, source, plan)
    env = build_env(scratch)
    cache = work / 'downloads'
    if iscc is None:
        # Keep a tool explicitly installed into a stable throwaway tool location.
        # Supplying --iscc instead is recommended on a machine with Inno installed.
        iscc = provision_inno(cache, work, env)
    else:
        iscc = iscc.resolve(strict=True)
    payload = stage_payload(source, scratch, cache, source / LAUNCHER, iscc, env)
    write_build_info(payload, make_build_info(source, plan.files, version, local_test=local_test))
    prepare_distribution_payload(payload)
    compiled = compile_installer(source, payload, scratch / 'compiled', version, iscc, env,
                                 basename=basename, fixture_defines=defines)
    output.mkdir(parents=True, exist_ok=True)
    # Publish via an exclusive rename of a complete file on the destination filesystem.
    with tempfile.NamedTemporaryFile(dir=output, delete=False) as stream:
        partial = Path(stream.name)
        with compiled.open('rb') as source:
            shutil.copyfileobj(source, stream)
    try:
        digest = sha256(partial)
        partial.rename(exe)  # Windows rename refuses an existing destination.
        with checksum.open('x', encoding='ascii', newline='\n') as stream:
            stream.write(f'{digest}  {exe.name}\n')
    finally:
        partial.unlink(missing_ok=True)
    print(f'{exe} ({exe.stat().st_size} bytes, SHA-256 {digest})', flush=True)
    return exe


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--work-dir', required=True, type=Path, help='External download/build scratch root')
    parser.add_argument('--output-dir', required=True, type=Path, help='External output directory')
    parser.add_argument('--version', required=True, help='Numeric release version, e.g. 1.0.0')
    parser.add_argument('--iscc', type=Path, help='Path to an existing Inno Setup 7 ISCC.exe')
    parser.add_argument('--local-test', action='store_true', help='Separate install identity and story library')
    args = parser.parse_args()
    try:
        build(ROOT, args.work_dir, args.output_dir, args.version, args.iscc, local_test=args.local_test)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.exit(1, f'Build failed: {exc}\n')


if __name__ == '__main__':
    main()
