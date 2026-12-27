"""Build an allowlisted source + compiled UI snapshot, never a bundled installer."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
TOP = {'Start-Nexus-Dungeon.bat', 'Enable-Phone-Access.bat', 'README.md', 'CONTRIBUTING.md', 'ARCHITECTURE.md', 'LICENSE', 'LICENSE.md'}
FRONT = {'package.json', 'package-lock.json', 'index.html', 'vite.config.ts', 'tsconfig.json', 'tsconfig.app.json', 'tsconfig.node.json'}
DENY_DIRS = {'data', 'backups', 'models', 'tokens', 'secrets', 'node_modules', 'venv', '.venv', '__pycache__', 'cache', '.cache', 'evidence', 'tests', 'e2e', 'shots', 'test-results', 'playwright-report'}
ASSETS = {'.html', '.js', '.css', '.svg', '.png', '.jpg', '.jpeg', '.webp', '.ico', '.woff', '.woff2', '.ttf', '.webmanifest'}


def allowed_file(relative):
    """Positive directory/extension allowlist, with private/generated denials."""
    p = PurePosixPath(relative)
    parts = p.parts
    lower = [x.lower() for x in parts]
    if not parts or any(x.startswith('.') or x in DENY_DIRS or x.startswith('e2e-results') for x in lower):
        return False
    if any(x in {'tokens.json', 'token.json', 'credentials.json', 'secrets.json'} for x in lower) or any(x in p.name.lower() for x in ('.test.', '.spec.')):
        return False
    name = p.name.lower()
    # Test helpers and smoke harnesses are development-only, wherever they live.
    if name.startswith('test_') or p.stem.lower().endswith('_test') or 'smoke' in name:
        return False
    if p.suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.pem', '.key', '.pfx', '.p12', '.map', '.log'} or name.endswith(('-wal', '-shm')):
        return False
    if len(parts) == 1:
        return p.name in TOP
    suffix = p.suffix.lower()
    if parts[0] == 'docs':
        return suffix == '.md'
    if parts[0] == 'scripts':
        return len(parts) == 2 and p.name in {'launch_nexus.py', 'build_release.py', 'Enable-Phone-Access.ps1'}
    if parts[0] == 'backend':
        if len(parts) == 2:
            return p.name in {'requirements.txt', 'requirements-semantic.txt', 'pyproject.toml'}
        if parts[1] == 'app':
            return suffix == '.py'
        if parts[1] == 'scripts':
            return suffix in {'.py', '.mjs', '.js', '.md'} or p.name in {'package.json', 'package-lock.json', 'requirements.txt'}
    if parts[0] == 'frontend':
        if len(parts) == 2:
            return p.name in FRONT
        if parts[1] == 'scripts':
            return len(parts) == 3 and p.name == 'serve-ui.mjs'
        if parts[1] in {'dist', 'public'}:
            return suffix in ASSETS
        if parts[1] == 'src':
            return suffix in {'.ts', '.tsx', '.css', '.svg', '.json'}
    if parts[0] == 'companion':
        return suffix in ASSETS | {'.json', '.md'}
    return False


def collect_files(root):
    root = Path(root).resolve()
    found = []
    for directory, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d.lower() not in DENY_DIRS and not d.startswith('e2e-results') and not Path(directory, d).is_symlink() and not Path(directory, d).is_junction())
        for name in sorted(files):
            file = Path(directory, name)
            rel = file.relative_to(root).as_posix()
            if allowed_file(rel) and not file.is_symlink() and file.resolve().is_relative_to(root):
                found.append((rel, file))
    return sorted(found)


def git_metadata(root):
    try:
        result = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=5)
        revision = result.stdout.strip() if result.returncode == 0 else None
        dirty = subprocess.run(['git', '-C', str(root), 'status', '--porcelain', '--untracked-files=normal'], capture_output=True, text=True, timeout=5)
        return {'revision': revision, 'dirty': bool(dirty.stdout) if dirty.returncode == 0 else None}
    except (OSError, subprocess.TimeoutExpired):
        return {'revision': None, 'dirty': None}


def build_release(root, output, version, *, build_ui=True):
    if not re.fullmatch(r'[0-9][0-9A-Za-z._-]{0,79}', version):
        raise ValueError('Invalid release version; use 1-80 safe version characters beginning with a digit')
    root, output = Path(root).resolve(), Path(output).resolve()
    if output.suffix.lower() != '.zip':
        raise ValueError('Output must end in .zip')
    if output.exists() or output.with_suffix('.zip.sha256').exists():
        raise FileExistsError(f'Refusing to overwrite release: {output}')
    if build_ui:
        # No install: the maintainer must explicitly provision build dependencies.
        npm = shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
        if not npm:
            raise RuntimeError('npm is missing; install build prerequisites explicitly')
        env = {k: v for k, v in os.environ.items() if k.upper() not in {'PYTHONPATH', 'PYTHONHOME', 'NODE_OPTIONS', 'NODE_PATH'}}
        subprocess.run([npm, 'run', 'build'], cwd=root / 'frontend', env=env, check=True, timeout=120)
    if not (root / 'frontend/dist/index.html').is_file():
        raise RuntimeError('Missing compiled frontend/dist/index.html')
    files = collect_files(root)
    manifest = {
        'format': 1, 'product': 'NEXUS Dungeon', 'version': version,
        'snapshot': True,
        'scope': 'Working-tree snapshot; not an installer or a claim of final integration/fresh-machine validation.',
        'created_utc': datetime.now(timezone.utc).isoformat(),
        'git': git_metadata(root), 'ui_built_this_run': build_ui,
        'runtimes': {'python': '3.12 (project venv, not bundled)', 'node': '>=22 (not bundled)', 'ollama': 'separately installed; models not bundled'},
        'entrypoint': 'Start-Nexus-Dungeon.bat', 'instructions': 'CONTRIBUTING.md',
        'excluded': ['private data/backups/models/tokens/.env', 'node_modules/venv/cache', 'tests/working fixtures/evidence logs/screenshots', 'source maps'],
        'files': [],
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_suffix('.zip.partial')
    try:
        with partial.open('xb') as stream:
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
                for rel, file in files:
                    before = file.stat()
                    data = file.read_bytes()
                    after = file.stat()
                    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                        raise RuntimeError(f'Source changed while packaging: {rel}; rebuild after integration settles')
                    manifest['files'].append({'path': rel, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
                    archive.writestr(rel, data)
                archive.writestr('RELEASE-MANIFEST.json', json.dumps(manifest, indent=2) + '\n')
        # Read every compressed entry back and compare its real content hash.
        with zipfile.ZipFile(partial) as archive:
            if archive.testzip() is not None:
                raise RuntimeError('ZIP CRC validation failed')
            for item in manifest['files']:
                if hashlib.sha256(archive.read(item['path'])).hexdigest() != item['sha256']:
                    raise RuntimeError(f"Archive content mismatch: {item['path']}")
        partial.rename(output)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    digest = hashlib.sha256(output.read_bytes()).hexdigest()
    output.with_suffix('.zip.sha256').write_text(f'{digest}  {output.name}\n', encoding='ascii')
    output.with_suffix('.manifest.json').write_text(json.dumps(manifest, indent=2) + '\n', encoding='utf-8')
    return {'zip': str(output), 'sha256': digest, 'file_count': len(manifest['files']) + 1, 'bytes': output.stat().st_size, 'ui_built_this_run': build_ui}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--version', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--skip-ui-build', action='store_true', help='Explicitly package existing dist; manifest records that no build ran')
    args = parser.parse_args()
    print(json.dumps(build_release(ROOT, args.output, args.version, build_ui=not args.skip_ui_build), indent=2))


if __name__ == '__main__':
    main()
