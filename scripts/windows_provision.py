"""Explicit, user-local Windows provider setup. Importing this module does no I/O.

The supervisor owns consent, service startup, settings and Tk dispatch. Callbacks
run on the calling thread and receive a stage-local fraction (0..1) or None.
"""

from contextlib import contextmanager
from pathlib import Path
from threading import Event
from typing import Callable
import ctypes
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile

Progress = Callable[[str, float | None], None]
GIB = 1 << 30
# Both 26B-A4B Gemma 4 narrators run partly on the GPU and partly in system RAM on
# 16 GB cards. Measured on an RTX 5080 16 GB at a 120K window (Ollama, q8_0 KV cache,
# flash attention): MeroMero Q4_K_M 12.4 of 17.6 GiB on the GPU, about 63 tokens/s.
DEFAULT_CONTEXT = 122880
MEROMERO = {"model": "hf.co/llmfan46/G4-MeroMero-26B-A4B-it-uncensored-heretic-GGUF:Q4_K_M",
            "label": "MeroMero Heretic 26B-A4B Q4_K_M — GPU + RAM",
            "bytes": 18_530_000_000, "context": DEFAULT_CONTEXT, "thinking": True}
ORION = {"model": "hf.co/bartowski/TheDrummer_Orion-26B-A4B-v1.1-GGUF:IQ4_XS",
         "label": "Orion 26B-A4B IQ4_XS — advanced, may offload to RAM",
         "bytes": 15471669363, "context": DEFAULT_CONTEXT, "thinking": True}
LARGE_NARRATORS = (MEROMERO, ORION)
# Reviewed narrator choices for the Models tab. These names are also the only
# additional Hugging Face repositories accepted by the local pull transport.
EPIGON = 'hf.co/Provider/Gemma-4-12B-Uncensored-Epigon-Delphinus-Gamma-RPG-GameMaster-GGUF:Q4_K_M'
QWEN_HERETIC = 'hf.co/bartowski/p-e-w_Qwen3-4B-Instruct-2507-heretic-GGUF:Q4_K_M'
RPBIZKIT = 'hf.co/RicardoEstep/RPBizkit-Gemma4-v2-26B-A4B-GGUF:Q4_K_M'
KERBEROS = 'hf.co/mradermacher/Kerberos-26B-A4B-GGUF:Q4_K_M'
STORY_GGUF = (RPBIZKIT, KERBEROS, EPIGON, QWEN_HERETIC)
STORY_FEED = 'https://raw.githubusercontent.com/Farenfv/NEXUS-Dungeon/main/narrators-v2.json'
# Published version number for the optional update notice. The download page is fixed here, never read from the file.
APP_RELEASE_FEED = 'https://raw.githubusercontent.com/Farenfv/NEXUS-Dungeon/main/latest-release.json'
APP_RELEASES_PAGE = 'https://github.com/Farenfv/NEXUS-Dungeon/releases'
STORY_CATALOG = {'revision': 2, 'models': [
    {'model': RPBIZKIT, 'label': 'RPBizkit v2 26B — fiction and character roleplay',
     'bytes': 17602428936, 'context': 32768, 'ram': 30, 'vram': 16, 'available': 8},
    {'model': KERBEROS, 'label': 'Kerberos 26B — suspense and dark fantasy',
     'bytes': 17211256346, 'context': 32768, 'ram': 30, 'vram': 16, 'available': 8},
    {'model': EPIGON, 'label': 'Epigon Delphinus Gamma 12B — roleplay and game mastering',
     'bytes': 7381396062, 'context': 16384, 'ram': 16, 'vram': 12, 'available': 6},
    {'model': 'qwen3.5:9b', 'label': 'Qwen3.5 9B — longer scenes and dialogue',
     'bytes': 6550825550, 'context': 16384, 'ram': 16, 'vram': 12, 'available': 6},
    {'model': 'qwen3.5:4b', 'label': 'Qwen3.5 4B — compact narrator',
     'bytes': 3324173934, 'context': 16384, 'ram': 12, 'vram': 8, 'available': 4},
    {'model': QWEN_HERETIC, 'label': 'Qwen3 4B Heretic — CPU-friendly dialogue',
     'bytes': 2497281580, 'context': 8192, 'ram': 12, 'vram': 0, 'available': 6},
]}
_CHUNK = 1 << 20
_DISK_RESERVE = 512 << 20
_IO_TIMEOUT = 15
_ATTEMPTS = 3
_RELEASE_HOSTS = {"github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"}
_RECEIPT = ".nexus-provision.json"
_CUDA_DIRS = {"cuda_v12", "cuda_v13"}
_MODELS = (
    # Name, display label, registry config + layer bytes, starter context,
    # physical RAM (GiB), dedicated VRAM (GiB, 0 = CPU-capable), available RAM (MiB).
    # Conservative setup rules, not measurements of peak memory or model quality.
    ("0.5b", "Tiny CPU fallback", 397821319, 4096, 4, 0, 1536),
    ("1.5b", "Lightweight CPU", 986061892, 8192, 7, 0, 2560),
    ("3b", "CPU-capable", 1929912432, 8192, 11, 0, 4096),
    ("7b", "Accelerated starter", 4683087332, 16384, 15, 8, 4096),
)
# Nominal classes, not runtime memory limits. A 16 GiB card can report 16303 MiB.
_NOMINAL_SLACK = 128 << 20
HARDWARE_PROFILES = {
    'low_end': ('NEXUS Low-end (CPU-capable)', 0, 4, 2),
    'lite': ('NEXUS Lite (8 GB)', 8, 16, 6),
    'balanced': ('NEXUS Balanced (12 GB)', 12, 24, 12),
    'ultra': ('NEXUS Ultra (16 GB)', 16, 30, 23),
}


class ProvisionError(RuntimeError):
    """Setup could not safely complete; suitable for display in the launcher."""


class ProvisionCancelled(ProvisionError):
    """The caller requested cancellation."""


class ProvisionUnavailable(ProvisionError):
    """Automatic setup is not supported for this provider or machine."""


class _Transient(ProvisionError):
    pass


class _InvalidDownload(ProvisionError):
    pass


def _cancelled(cancel: Event) -> None:
    if cancel.is_set():
        raise ProvisionCancelled("Setup cancelled.")


def _existing_ancestor(data: Path) -> Path:
    p = data.absolute()
    while not p.exists() and p.parent != p:
        p = p.parent
    return p


def _native_arch() -> str:
    # IsWow64Process2 reports the native machine even under x64 emulation.
    k32 = ctypes.windll.kernel32
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    probe = k32.IsWow64Process2
    probe.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ushort), ctypes.POINTER(ctypes.c_ushort)]
    process, native = ctypes.c_ushort(), ctypes.c_ushort()
    if not probe(k32.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
        return "unknown"
    return {0x8664: "amd64", 0xAA64: "arm64"}.get(native.value, "unknown")


def _memory_status() -> tuple[int, int]:
    # MEMORYSTATUSEX: two DWORDs followed by seven DWORDLONGs.
    class MemoryStatus(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                    ("total", ctypes.c_ulonglong), ("remaining", ctypes.c_ulonglong * 6)]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return 0, 0
    return int(status.total), int(status.remaining[0])  # ullAvailPhys, not commit or page file


def _cpu_features() -> tuple[str, ...]:
    probe = ctypes.windll.kernel32.IsProcessorFeaturePresent
    return tuple(name for name, code in (('AVX', 39), ('AVX2', 40)) if probe(code))


def _system_directory() -> Path | None:
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
    return Path(buffer.value) if 0 < length < len(buffer) else None


def _dxgi_adapters() -> list[tuple[int, str, int]]:
    """Enumerate local hardware with DXGI 1.1, without creating a GPU device."""
    class AdapterDesc(ctypes.Structure):
        _fields_ = [('name', ctypes.c_wchar * 128), ('vendor', ctypes.c_uint32),
                    ('device', ctypes.c_uint32), ('subsystem', ctypes.c_uint32), ('revision', ctypes.c_uint32),
                    ('dedicated_video', ctypes.c_size_t), ('dedicated_system', ctypes.c_size_t),
                    ('shared_system', ctypes.c_size_t), ('luid', ctypes.c_uint32 * 2), ('flags', ctypes.c_uint32)]

    def method(obj, slot, result, *args):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        return ctypes.WINFUNCTYPE(result, ctypes.c_void_p, *args)(table[slot])

    system = _system_directory()
    if system is None:
        return []
    dll = ctypes.WinDLL(str(system / 'dxgi.dll'), winmode=0x0800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
    create = dll.CreateDXGIFactory1
    create.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    create.restype = ctypes.c_int32
    iid = (ctypes.c_uint32 * 4).from_buffer_copy(uuid.UUID('770aae78-f26f-4dba-a829-253c83d1b387').bytes_le)
    factory = ctypes.c_void_p()
    if create(ctypes.byref(iid), ctypes.byref(factory)) < 0 or not factory.value:
        return []
    adapters = []
    try:
        # IUnknown::Release=2; IDXGIFactory1::EnumAdapters1=12; IDXGIAdapter1::GetDesc1=10.
        enum = method(factory, 12, ctypes.c_int32, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))
        for index in range(32):
            adapter = ctypes.c_void_p()
            if enum(factory, index, ctypes.byref(adapter)) < 0 or not adapter.value:
                break
            try:
                desc = AdapterDesc()
                if (method(adapter, 10, ctypes.c_int32, ctypes.POINTER(AdapterDesc))(adapter, ctypes.byref(desc)) >= 0
                        and not desc.flags & 3):  # reject software and remote adapters
                    adapters.append((int(desc.vendor), desc.name[:100], int(desc.dedicated_video)))
            finally:
                method(adapter, 2, ctypes.c_ulong)(adapter)
    finally:
        method(factory, 2, ctypes.c_ulong)(factory)
    return adapters


def _parse_nvidia(output: str) -> tuple[str, int, bool]:
    candidates = []
    for row in output.splitlines():
        fields = row.rsplit(",", 3)
        if len(fields) != 4:
            continue
        name, ram, driver, capability = (f.strip() for f in fields)
        if not (name and re.fullmatch(r"[0-9]{1,6}", ram) and
                re.fullmatch(r"[0-9]{3,4}\.[0-9]{1,2}", driver) and
                re.fullmatch(r"[0-9]{1,2}\.[0-9]", capability)):
            continue
        mib = int(ram)
        version = tuple(map(int, driver.split(".")))
        compute = tuple(map(int, capability.split(".")))
        # Ollama's Windows NVIDIA driver floor; CUDA runtime selection stays
        # with Ollama. Do not sum memory across adapters or use shared RAM.
        candidates.append((name[:100], mib << 20, mib > 0 and version >= (551, 61) and compute >= (5, 0)))
    return max(candidates, key=lambda c: (c[2], c[1]), default=("", 0, False))


def _nvidia() -> tuple[str, int, bool]:
    sysdir = _system_directory()
    exe = sysdir / "nvidia-smi.exe" if sysdir is not None else None
    # Never execute PATH-, CWD-, or environment-selected GPU probes.
    if exe is None or not exe.is_file() or _is_link(exe.lstat()):
        return "", 0, False
    try:
        result = subprocess.run(
            [str(exe), "--query-gpu=name,memory.total,driver_version,compute_cap", "--format=csv,noheader,nounits"],
            executable=str(exe), cwd=sysdir, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL, timeout=4, check=True, creationflags=subprocess.CREATE_NO_WINDOW,
            encoding="utf-8", errors="replace",
        )
        return _parse_nvidia(result.stdout)
    except (OSError, subprocess.SubprocessError):
        return "", 0, False


def _amd_vulkan() -> bool:
    import winreg
    sysdir = _system_directory()
    if sysdir is None or not (sysdir / 'vulkan-1.dll').is_file():
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Enum\PCI') as pci:
            for index in range(winreg.QueryInfoKey(pci)[0]):
                vendor = winreg.EnumKey(pci, index)
                if not vendor.upper().startswith('VEN_1002&'):
                    continue
                with winreg.OpenKey(pci, vendor) as card:
                    for number in range(winreg.QueryInfoKey(card)[0]):
                        with winreg.OpenKey(card, winreg.EnumKey(card, number)) as device:
                            try:
                                if winreg.QueryValueEx(device, 'ClassGUID')[0].lower() == '{4d36e968-e325-11ce-bfc1-08002be10318}':
                                    return True
                            except OSError:
                                pass
    except OSError:
        pass
    return False


def hardware(data: Path) -> dict:
    """Read-only inventory, not admission for loading any provider."""
    windows = sys.platform == "win32"
    build = sys.getwindowsversion().build if windows else 0
    arch, ram, available, gpu, vram, cuda = 'unknown', 0, 0, '', 0, False
    features, adapters, vulkan = (), [], False
    if windows:
        try:
            arch = _native_arch()
            ram, available = _memory_status()
            features = _cpu_features()
            if arch == "amd64" and build >= 19045:
                gpu, vram, cuda = _nvidia()
        except (OSError, AttributeError):
            pass
        try:
            adapters = _dxgi_adapters()
        except (OSError, AttributeError):
            pass
        if arch == 'amd64' and build >= 19045 and not cuda:
            vulkan = _amd_vulkan()
    vendor = 0x10DE if gpu else 0
    if not cuda:
        pool = [a for a in adapters if a[0] == 0x1002] if vulkan else adapters
        if pool:
            vendor, gpu, vram = max(pool, key=lambda a: a[2])
        elif vulkan:
            # A driver/registry signal alone says nothing about dedicated capacity.
            vendor, gpu, vram = 0x1002, '', 0
    try:
        free = shutil.disk_usage(_existing_ancestor(data)).free
    except OSError:
        free = None
    return {'windows': windows, 'windows_build': build, 'arch': arch,
            'ram_bytes': ram, 'ram_available_bytes': available, 'cpu_features': features,
            'cpu_logical': os.cpu_count(), 'disk_free_bytes': free, 'gpu': gpu,
            'gpu_vendor': {0x10DE: 'NVIDIA', 0x1002: 'AMD', 0x8086: 'Intel'}.get(vendor, 'Unknown'),
            'vram_bytes': vram, 'nvidia_cuda': cuda, 'amd_vulkan': vulkan,
            'backend_candidate': 'CUDA' if cuda else 'Vulkan' if vulkan else 'CPU'}


def managed_backend(info: dict) -> str:
    if info.get('arch', 'amd64') == 'amd64':
        if info.get('nvidia_cuda') is True:
            return 'nvidia'
        if info.get('amd_vulkan') is True:
            return 'vulkan'
    return 'cpu'


def _accelerated_vram(info: dict) -> int:
    if managed_backend(info) != 'cpu':
        return info.get('vram_bytes') or 0
    return 0


def profile_fits(info: dict, key: str) -> bool:
    _, video, host, disk = HARDWARE_PROFILES[key]
    free = info.get('disk_free_bytes')
    return bool(free is not None and free >= disk * GIB and (info.get('ram_bytes') or 0) >= host * GIB
                and (not video or _accelerated_vram(info) >= video * GIB - _NOMINAL_SLACK)
                and (key != 'low_end' or _starters(info, cpu_only=True)))


def recommended_profile(info: dict) -> str | None:
    """Recommend a planning tier; neither capacity nor this result admits a load."""
    return next((key for key in reversed(HARDWARE_PROFILES) if profile_fits(info, key)), None)


def _starters(info: dict, *, cpu_only: bool = False) -> list[dict]:
    ram = info.get("ram_bytes") or 0
    vram = 0 if cpu_only else _accelerated_vram(info)
    free = info.get('model_disk_free_bytes', info.get('disk_free_bytes'))
    available = info.get('ram_available_bytes')
    results = []
    for size, label, nbytes, ctx, min_ram, min_vram, min_available in reversed(_MODELS):
        if (ram >= min_ram * GIB and (available is None or available >= min_available << 20) and
                (not min_vram or vram >= min_vram * GIB - _NOMINAL_SLACK) and
                free is not None and free >= nbytes + _DISK_RESERVE):
            results.append({"model": f"qwen2.5:{size}-instruct-q4_K_M", "label": f"Qwen2.5 {size.upper()} — {label}",
                            "bytes": nbytes, "context": ctx, "thinking": False})
    return results


def recommend(info: dict) -> dict:
    """Choose a starter model; never change saved model or context settings."""
    starters = _starters(info, cpu_only=recommended_profile(info) == 'low_end')
    if not starters:
        raise ProvisionUnavailable("Not enough confirmed RAM or free space for the smallest recommended local model.")
    return starters[0]


def large_narrator_fits(info: dict, item: dict) -> bool:
    """Screen large hybrid catalog entries. Runtime fit and peak memory remain unverified."""
    ram = info.get("ram_bytes") or 0
    free = info.get('model_disk_free_bytes', info.get('disk_free_bytes'))
    available = info.get('ram_available_bytes')
    gpu = _accelerated_vram(info) >= 12 * GIB - _NOMINAL_SLACK
    return (gpu and ram >= 24 * GIB and (available is None or available >= 6 * GIB)
            and free is not None and free >= item['bytes'] + 4 * GIB)


def catalog(info: dict, *, profile: str | None = None) -> list[dict]:
    """Fresh setup guidance only. Keep all existing models available separately."""
    suggested = recommended_profile(info)
    profile = profile if profile in HARDWARE_PROFILES else suggested
    large = [dict(item, recommended=False) for item in LARGE_NARRATORS if large_narrator_fits(info, item)
             and profile in {'balanced', 'ultra'}]
    # Only the nominal Ultra NVIDIA tier has historical 120K hybrid evidence.
    # Other eligible tiers expose advanced models, but do not default to them.
    prefer_large = bool(large and profile == suggested == 'ultra' and info.get('nvidia_cuda') is True)
    if prefer_large:
        large[0]['recommended'] = True
    starter = [dict(item, recommended=i == 0 and not prefer_large)
               for i, item in enumerate(_starters(info, cpu_only=profile == 'low_end'))]
    return large + starter if prefer_large else starter + large


def check_story_catalog(value):
    """Only data, never commands, URLs, cloud tags or arbitrary registries."""
    if not isinstance(value, dict) or set(value) != {'revision', 'models'}:
        raise ValueError('Invalid narrator catalog.')
    rows = value['models']
    if (type(value['revision']) is not int or value['revision'] < STORY_CATALOG['revision']
            or not isinstance(rows, list) or not 1 <= len(rows) <= 24):
        raise ValueError('Unsupported narrator catalog.')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or row.keys() != STORY_CATALOG['models'][0].keys():
            raise ValueError('Invalid narrator fields.')
        name, label = row['model'], row['label']
        if (not isinstance(name, str) or name.casefold() in seen or name.startswith('qwen2.5:')
                or (name not in STORY_GGUF and
                    not re.fullmatch(r'[a-z0-9][a-z0-9_.-]{0,47}:[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', name))
                or 'cloud' in name.lower() or name.endswith(':latest')
                or not isinstance(label, str) or not label.isprintable() or not 1 <= len(label) <= 96):
            raise ValueError('Invalid narrator identity.')
        seen.add(name.casefold())
        for key, minimum, maximum in (('bytes', 100_000_000, 64 * GIB), ('context', 2048, 131072),
                                      ('ram', 4, 512), ('vram', 0, 128), ('available', 1, 512)):
            if type(row[key]) is not int or not minimum <= row[key] <= maximum:
                raise ValueError('Invalid narrator requirements.')
    return value


def current_story_catalog(config):
    try:
        return check_story_catalog(config.get('story_catalog'))
    except ValueError:
        return STORY_CATALOG


def fetch_story_catalog():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect(False))
    with opener.open(STORY_FEED, timeout=5) as response:
        raw = response.read(12289)
    if len(raw) > 12288:
        raise ValueError('Narrator catalog too large.')
    return check_story_catalog(json.loads(raw))


def check_app_release(value):
    """Only a version number and a short display name."""
    if not isinstance(value, dict) or set(value) != {'version', 'name'}:
        raise ValueError('Invalid release file.')
    version, name = value['version'], value['name']
    if not isinstance(version, str) or not re.fullmatch(r'\d{1,5}(\.\d{1,5}){3}', version, re.ASCII):
        raise ValueError('Invalid release version.')
    if not isinstance(name, str) or not name.isprintable() or not 1 <= len(name) <= 40:
        raise ValueError('Invalid release name.')
    return value


def newer_version(candidate, installed):
    def parts(value):
        return tuple(int(part) for part in value.split('.'))
    try:
        return parts(candidate) > parts(installed)
    except (AttributeError, ValueError):
        return False


def fetch_app_release():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect(False))
    with opener.open(APP_RELEASE_FEED, timeout=5) as response:
        raw = response.read(1025)
    if len(raw) > 1024:
        raise ValueError('Release file too large.')
    return check_app_release(json.loads(raw))


def story_choices(info, config):
    """Filter the curated list locally and keep the tested starter fallbacks."""
    profile = config.get('hardware_profile')
    if profile not in HARDWARE_PROFILES:
        profile = recommended_profile(info)
    base = catalog(info, profile=profile)
    vram = _accelerated_vram(info)
    if profile in HARDWARE_PROFILES:
        vram = min(vram, HARDWARE_PROFILES[profile][1] * GIB)
    free = info.get('model_disk_free_bytes', info.get('disk_free_bytes')) or 0
    available = info.get('ram_available_bytes')
    picks = [dict(item, recommended=False) for item in current_story_catalog(config)['models']
             if (info.get('ram_bytes') or 0) >= item['ram'] * GIB
             and (available is None or available >= item['available'] * GIB)
             and free >= item['bytes'] + _DISK_RESERVE
             and vram + _NOMINAL_SLACK >= item['vram'] * GIB]
    if not picks:
        return base
    if base and base[0]['model'] == MEROMERO['model'] and base[0]['recommended']:
        # Keep proven long-context choices near the top on Ultra PCs.
        large = [item for item in picks if item['vram'] >= 16]
        light = [item for item in picks if item['vram'] < 16]
        if large:
            large[0]['recommended'] = True
            base[0]['recommended'] = False
        return large + base[:2] + light + base[2:]
    picks[0]['recommended'] = True
    return picks + [dict(row, recommended=False) for row in base]


def setup_context(tags: list[str], downloaded: str | None, *, config=None) -> int:
    """Use one model setting, independent of catalog refreshes and hardware estimates."""
    model = (downloaded or (tags[0] if len(tags) == 1 else '')).casefold()
    overrides = (config or {}).get('narrator_contexts')
    if isinstance(overrides, dict):
        size = overrides.get(model)
        if type(size) is int and 2048 <= size <= 262144:
            return size
    return DEFAULT_CONTEXT


def ollama_setting(name: str, environ=None, *, registry=None) -> str:
    """Read persisted Windows settings even if Explorer has a stale environment."""
    if environ is not None:
        return environ.get(name, '').strip()
    current = os.environ.get(name, '').strip()
    if current:
        return current
    if os.name == 'nt':
        if registry is None:
            import winreg as registry
        for hive, key in ((registry.HKEY_CURRENT_USER, 'Environment'),
                          (registry.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\Session Manager\Environment')):
            try:
                with registry.OpenKey(hive, key) as entry:
                    value, kind = registry.QueryValueEx(entry, name)
                    if isinstance(value, str) and value.strip():
                        return (registry.ExpandEnvironmentStrings(value) if kind == registry.REG_EXPAND_SZ else value).strip()
            except OSError:
                continue
    return ''


def default_model_dir(data: Path, environ=None) -> Path:
    """Where a NEXUS-managed Ollama keeps models.

    A user choice wins; an existing install keeps its own store so nothing is
    downloaded twice; otherwise use Ollama's normal location (OLLAMA_MODELS or
    %USERPROFILE%\\.ollama\\models), which also reuses models the user already has.
    """
    try:
        chosen = json.loads((data / "launcher.json").read_text(encoding="utf-8")).get("model_dir")
    except (OSError, ValueError, AttributeError):
        chosen = None
    if isinstance(chosen, str) and chosen.strip():
        return Path(chosen)
    configured = ollama_setting('OLLAMA_MODELS', environ)
    if configured:
        return Path(configured)
    env = os.environ if environ is None else environ
    system = Path(env.get("USERPROFILE") or Path.home()) / ".ollama" / "models"
    legacy = data / "model-store"
    old, normal = store_models(legacy), store_models(system)
    # An older NEXUS kept its own store. Use it only when it holds models the
    # normal Ollama store lacks; otherwise the normal store (which usually has
    # everything, e.g. MeroMero pulled with Ollama) wins, so no installed model
    # is hidden and nothing is downloaded twice.
    if old and len(old - normal) > len(normal - old):
        return legacy
    return system


def _store_manifests(store: Path):
    root = store / "manifests"
    try:
        for manifest in root.rglob("*"):
            if manifest.is_file():
                parts = manifest.relative_to(root).parts
                if len(parts) >= 3:
                    host, *name, tag = parts
                    name = "/".join(name)
                    if host == "registry.ollama.ai" and name.startswith("library/"):
                        name = name[len("library/"):]
                    elif host != "registry.ollama.ai":
                        name = f"{host}/{name}"
                    yield f"{name}:{tag}", manifest
    except OSError:
        pass


def store_models(store: Path) -> set[str]:
    """Model tags with a manifest, not a guarantee that their blobs exist."""
    return {name for name, _ in _store_manifests(store)}


def _manifest_parts(parts):
    host, *name, tag = parts
    name = '/'.join(name)
    if host == 'registry.ollama.ai':
        name = name.removeprefix('library/')
    else:
        name = f'{host}/{name}'
    return f'{name}:{tag}'


def _complete_manifest(store, manifest, path_info):
    """Validate sizes and small digests, not the full weights or inference."""
    try:
        info = path_info(manifest)
        if info is None or not stat.S_ISREG(info.st_mode) or info.st_size > 256 * 1024:
            return False
        with manifest.open('rb') as stream:
            raw = stream.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            return False
        info = json.loads(raw)
        layers = info['layers']
        if info.get('schemaVersion') != 2 or not isinstance(layers, list) or len(layers) > 256:
            return False
        if not any(isinstance(row, dict) and row.get('mediaType') == 'application/vnd.ollama.image.model'
                   and type(row.get('size')) is int and row['size'] > 0 for row in layers):
            return False
        for row in (info['config'], *layers):
            digest, size = row['digest'], row['size']
            if not isinstance(digest, str) or not re.fullmatch(r'sha256:[a-f0-9]{64}', digest) or type(size) is not int or size < 0:
                return False
            blob = store / 'blobs' / digest.replace(':', '-')
            meta = path_info(blob)
            if meta is None or not stat.S_ISREG(meta.st_mode) or meta.st_size != size:
                return False
            if size <= 4 * 1024 * 1024:
                with blob.open('rb') as stream:
                    if hashlib.sha256(stream.read(size + 1)).hexdigest() != digest[7:]:
                        return False
        return True
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return False


def present_store_models(store: Path, advertised: list[str]) -> list[str]:
    """Validate managed manifests and blob sizes, plus digests of small sidecars."""
    if not advertised:
        return []
    names = {name.casefold() for name in advertised}
    present = {key for name, manifest in _store_manifests(store) if (key := name.casefold()) in names
               and _complete_manifest(store, manifest, Path.stat)}
    return [name for name in advertised if name.casefold() in present]


def offline_model_inventory(data, config, path_info):
    """Read the candidate managed library without launching Ollama or following links."""
    def manifests(store):
        root = store / 'manifests'
        pending, out, visited = [root], {}, 0
        while pending:
            folder = pending.pop()
            info = path_info(folder)
            if info is None or not stat.S_ISDIR(info.st_mode):
                continue
            for path in folder.iterdir():
                visited += 1
                parts = path.relative_to(root).parts
                if visited > 2048 or len(parts) > 12:
                    raise OSError('Model inventory exceeds passive inspection bounds.')
                try:
                    meta = path_info(path)
                except OSError:
                    continue  # linked or unavailable entry is not a verified manifest
                if meta is None:
                    continue
                if stat.S_ISDIR(meta.st_mode):
                    pending.append(path)
                elif stat.S_ISREG(meta.st_mode) and len(parts) >= 3:
                    out[_manifest_parts(parts)] = path
        return out

    configured = config.get('model_dir') or ollama_setting('OLLAMA_MODELS')
    if configured:
        store = Path(configured)
        rows = manifests(store)
    else:
        store = Path(os.environ.get('USERPROFILE') or Path.home()) / '.ollama' / 'models'
        legacy = data / 'model-store'
        rows, old = manifests(store), manifests(legacy)
        if len(old.keys() - rows.keys()) > len(rows.keys() - old.keys()):
            store, rows = legacy, old
    return store, {name: _complete_manifest(store, path, path_info) for name, path in rows.items()}


def save_model_dir(data: Path, folder: Path | None) -> None:
    path = data / "launcher.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
        config = config if isinstance(config, dict) else {}
    except (OSError, ValueError):
        config = {}
    if folder is None:
        config.pop("model_dir", None)
    else:
        config["model_dir"] = str(folder)
    data.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def delete_model(base: str, name: str) -> None:
    """Remove one model through the local Ollama API (the caller confirms with the user)."""
    if not re.fullmatch(r"(?:hf\.co/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+|(?:[A-Za-z0-9][A-Za-z0-9_-]*/)?[A-Za-z0-9][A-Za-z0-9_.-]*)"
                        r"(?::[A-Za-z0-9][A-Za-z0-9_.-]*)?", name or "") or len(name) > 200:
        raise ProvisionError("Not a local Ollama model name.")
    endpoint = _pull_endpoint(base, "placeholder").rsplit("/", 1)[0] + "/delete"
    req = urllib.request.Request(endpoint, json.dumps({"model": name}).encode("utf-8"),
                                 {"Content-Type": "application/json"}, method="DELETE")
    with urllib.request.build_opener(_Redirect(False)).open(req, timeout=_IO_TIMEOUT) as response:
        if response.status != 200:
            raise ProvisionError(f"Ollama could not remove {name} ({response.status}).")


class _Redirect(urllib.request.HTTPRedirectHandler):
    max_redirections = 4
    max_repeats = 1

    def __init__(self, allow_release: bool):
        self.allow_release = allow_release

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not self.allow_release or not _release_url(newurl):
            fp.close()
            raise ProvisionError("Unexpected HTTP redirect; setup did not follow it.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _release_url(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    return parsed.scheme == "https" and parsed.netloc.lower() in _RELEASE_HOSTS and not parsed.fragment


def _network_failure(exc: Exception) -> ProvisionError:
    if isinstance(exc, urllib.error.HTTPError):
        exc.close()
        if exc.code in (408, 429, 500, 502, 503, 504):
            return _Transient(f"HTTP {exc.code}")
        return ProvisionError(f"Provider request failed (HTTP {exc.code}).")
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, ssl.SSLError):
        return ProvisionError("Secure provider connection failed.")
    return _Transient("Provider connection was interrupted or timed out.")


def _open(req: urllib.request.Request, *, release: bool):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _Redirect(release))
    try:
        return opener.open(req, timeout=_IO_TIMEOUT)
    except (OSError, http.client.HTTPException) as exc:
        raise _network_failure(exc) from exc


def _open_release(url: str, *, offset: int = 0):
    if not _release_url(url):
        raise ProvisionError("Not an approved official release URL.")
    headers = {"Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    return _open(urllib.request.Request(url, headers=headers), release=True)


def _open_pull(req: urllib.request.Request):
    return _open(req, release=False)


def _read_chunk(response, count: int) -> bytes:
    # read1 avoids waiting to fill an entire chunk when a stream dribbles data.
    try:
        return response.read1(count)
    except (OSError, http.client.HTTPException) as exc:
        raise _network_failure(exc) from exc


def _retry(operation: str, attempt: Callable[[], None], progress: Progress, cancel: Event) -> None:
    for i in range(_ATTEMPTS):
        _cancelled(cancel)
        try:
            attempt()
            return
        except _Transient as exc:
            _cancelled(cancel)
            if i + 1 == _ATTEMPTS:
                raise ProvisionError(f"{operation} failed after {_ATTEMPTS} attempts: {exc}") from exc
            progress(f"{operation} interrupted; retrying ({i + 2}/{_ATTEMPTS})…", None)
            cancel.wait(2 ** i)


def _pull_endpoint(base: str, name: str) -> str:
    match = re.fullmatch(r"http://(127\.0\.0\.1|localhost|\[::1\])(?::([0-9]{1,5}))?/?", base)
    if not match or (match[2] and not 1 <= int(match[2]) <= 65535):
        raise ProvisionError("Model pulls require a loopback Ollama HTTP origin.")
    if name not in {MEROMERO["model"], ORION["model"], *STORY_GGUF} and (len(name) > 160 or not re.fullmatch(
        r"(?:[A-Za-z0-9][A-Za-z0-9_-]*/)?[A-Za-z0-9][A-Za-z0-9_.-]*(?::[A-Za-z0-9][A-Za-z0-9_.-]*)?", name
    )):
        raise ProvisionError("Use a local Ollama registry model name, not a URL or external registry.")
    if any(part == "cloud" or part.endswith("-cloud") for part in re.split(r"[/:]", name.lower())):
        raise ProvisionError("Cloud models are not supported.")
    host = "127.0.0.1" if match[1] == "localhost" else match[1]
    return f"http://{host}:{match[2] or '11434'}/api/pull"


def _pull_events(response, cancel: Event, deadline: float):
    pending = b""
    total = 0
    while True:
        _cancelled(cancel)
        if time.monotonic() >= deadline:
            raise ProvisionError("Model pull exceeded the setup time limit.")
        chunk = _read_chunk(response, 16384)
        _cancelled(cancel)
        total += len(chunk)
        lines = (pending + chunk).split(b"\n")
        pending = lines.pop()
        if not chunk:
            lines.append(pending)
        if total > 64 << 20 or len(pending) > 65536 or any(len(line) > 65536 for line in lines):
            raise ProvisionError("Ollama returned an oversized progress stream.")
        for line in lines:
            if line.strip():
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError) as exc:
                    raise ProvisionError("Ollama returned invalid NDJSON progress.") from exc
                if not isinstance(event, dict):
                    raise ProvisionError("Ollama returned an invalid progress event.")
                yield event
        if not chunk:
            return


def _display(value: str) -> str:
    return "".join(c for c in value[:240] if c.isprintable()).strip()


def pull_model(base: str, name: str, progress: Progress, cancel: Event) -> None:
    """Stream an explicit local Ollama pull; return only after terminal success."""
    _cancelled(cancel)
    endpoint = _pull_endpoint(base, name)
    req = urllib.request.Request(endpoint, json.dumps({"model": name, "stream": True}).encode("utf-8"),
                                 {"Content-Type": "application/json", "Accept": "application/x-ndjson"})
    deadline = time.monotonic() + 6 * 3600

    def attempt() -> None:
        progress(f"Pulling {name} through local Ollama…", None)
        _cancelled(cancel)
        last = ("", 0.0)
        with _open_pull(req) as response:
            if response.status != 200:
                raise ProvisionError(f"Unexpected Ollama HTTP response ({response.status}).")
            for event in _pull_events(response, cancel, deadline):
                _cancelled(cancel)
                if "error" in event:
                    error = event["error"]
                    raise ProvisionError("Ollama pull failed: " + (_display(error) if isinstance(error, str) else "provider error"))
                status = event.get("status")
                if status == "success":
                    progress(f"Model ready: {name}", 1.0)
                    return
                if not isinstance(status, str) or not _display(status):
                    raise ProvisionError("Ollama progress is missing its status.")
                label = _display(status)
                size, done = event.get("total"), event.get("completed")
                fraction = None
                if type(size) is int and type(done) is int and 0 <= done <= size <= 1 << 50 and size:
                    fraction = min(done / size, 0.999)
                now = time.monotonic()
                if label != last[0] or now - last[1] >= 0.2:
                    progress(label, fraction)
                    last = (label, now)
        raise _Transient("Ollama closed the pull stream without reporting success.")

    _retry("Model pull", attempt, progress, cancel)


def _manifest() -> dict:
    try:
        path = Path(__file__).with_name("windows_assets.json")
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProvisionError("The packaged Windows asset pins are missing or invalid.") from exc


def _check_space(path: Path, needed: int) -> None:
    if shutil.disk_usage(path).free < needed + _DISK_RESERVE:
        raise ProvisionError("Not enough free space on the NEXUS data drive for Ollama setup.")


def _download(url: str, path: Path, asset: dict, progress: Progress, cancel: Event, *, resume: bool = False) -> None:
    expected = asset["bytes"]
    deadline = time.monotonic() + 3 * 3600
    seen, digest = 0, hashlib.sha256()

    def verify_digest() -> None:
        if digest.hexdigest() != asset["sha256"]:
            raise _InvalidDownload("Ollama ZIP SHA-256 does not match the release pin; retry setup for a fresh copy.")

    def attempt() -> None:
        nonlocal seen, digest
        _cancelled(cancel)
        if seen == expected:
            verify_digest()
            return
        offset = seen
        progress(f"Downloading official Ollama ZIP ({offset:,} / {expected:,} bytes)…", offset / expected)
        last = time.monotonic()
        if last >= deadline:
            raise ProvisionError("Ollama ZIP download exceeded the setup time limit.")
        with (_open_release(url, offset=offset) if offset else _open_release(url)) as response:
            _cancelled(cancel)
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                raise _InvalidDownload("Unexpected response encoding for the Ollama ZIP download.")
            if response.status == 206 and offset:
                if response.headers.get("Content-Range") != f"bytes {offset}-{expected - 1}/{expected}":
                    raise _InvalidDownload("Ollama ZIP Content-Range does not match the requested pinned range.")
                remaining = expected - offset
            elif response.status == 200 and response.headers.get("Content-Range") is None:
                remaining = expected
                if seen:
                    # Some hosts ignore Range. Never append a full response to the partial.
                    out.seek(0)
                    out.truncate()
                    seen, digest = 0, hashlib.sha256()
                    progress(f"Restarting Ollama ZIP download (0 / {expected:,} bytes)…", 0.0)
            else:
                raise _InvalidDownload("Unexpected response status for the Ollama ZIP download.")
            declared = response.headers.get("Content-Length")
            if declared is not None and declared != str(remaining):
                raise _InvalidDownload("Ollama ZIP Content-Length does not match the pinned size.")
            while True:
                _cancelled(cancel)
                if time.monotonic() >= deadline:
                    raise ProvisionError("Ollama ZIP download exceeded the setup time limit.")
                chunk = _read_chunk(response, min(_CHUNK, expected - seen + 1))
                _cancelled(cancel)
                if not chunk:
                    break
                if len(chunk) > expected - seen:
                    raise _InvalidDownload("Ollama ZIP exceeded the pinned size.")
                out.write(chunk)
                digest.update(chunk)
                seen += len(chunk)
                now = time.monotonic()
                if now - last >= 0.2:
                    progress(f"Downloading official Ollama ZIP ({seen:,} / {expected:,} bytes)…",
                             min(seen / expected, 0.999))
                    last = now
        if seen != expected:
            raise _Transient("Ollama ZIP download ended before the pinned size.")
        verify_digest()

    owned = False
    try:
        _cancelled(cancel)
        existing = _cached_size(path) if resume else None
        with path.open("r+b" if existing is not None else "xb") as out:
            owned = True
            if existing is not None:
                if existing > expected:
                    raise _InvalidDownload("Cached Ollama ZIP exceeded the pinned size; retry setup for a fresh copy.")
                if existing:
                    progress(f"Checking {existing:,} saved Ollama download bytes…", None)
                while chunk := out.read(_CHUNK):
                    _cancelled(cancel)
                    digest.update(chunk)
                    seen += len(chunk)
                    if seen > expected:
                        raise _InvalidDownload("Cached Ollama ZIP exceeded the pinned size; retry setup for a fresh copy.")
            _retry("Ollama download", attempt, progress, cancel)
    except BaseException as exc:
        if owned and (not resume or isinstance(exc, _InvalidDownload)):
            path.unlink(missing_ok=True)
        raise


_RESERVED = re.compile(r"(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?", re.IGNORECASE)


def _parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.split("/"))
    if len(name) > 220 or len(parts) > 12 or any(
        not re.fullmatch(r"[A-Za-z0-9_.+() -]{1,100}", p) or p.endswith((".", " ")) or _RESERVED.fullmatch(p)
        for p in parts
    ):
        raise ProvisionError("Ollama ZIP contains an unsafe Windows path.")
    return parts


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _check_dir(path: Path, *, create: bool = False) -> None:
    if create:
        path.mkdir(exist_ok=True)
    meta = path.lstat()
    if not stat.S_ISDIR(meta.st_mode) or _is_link(meta):
        raise ProvisionError(f"Expected a real directory, not a link or reparse point: {path}")


def _cached_size(path: Path) -> int | None:
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(meta.st_mode) or _is_link(meta) or meta.st_nlink != 1:
        raise ProvisionError(f"Expected an ordinary NEXUS download cache file: {path.name}")
    return meta.st_size


@contextmanager
def _download_lock(path: Path):
    _cached_size(path)
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ProvisionError("Another Ollama setup holds this download. Wait for it to finish, then retry.") from exc
        yield  # the OS releases the lock even if the launcher exits unexpectedly


def _members(archive: zipfile.ZipFile, asset: dict, mode: str):
    items = archive.infolist()
    if len(items) != asset["entries"] or sum(i.file_size for i in items) != asset["expanded_bytes"]:
        raise ProvisionError("Ollama ZIP does not match its pinned expanded size or entry count.")
    seen = {}
    selected = []
    explicit = set()
    for item in items:
        name = item.orig_filename
        directory = item.is_dir()
        parts = _parts(name[:-1] if directory else name)
        file_type = stat.S_IFMT(item.external_attr >> 16)
        if (item.flag_bits & 1 or item.external_attr & 0x400 or
                file_type not in (0, stat.S_IFDIR if directory else stat.S_IFREG) or
                item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) or
                (directory and item.file_size) or parts[0].lower() == _RECEIPT):
            raise ProvisionError("Ollama ZIP contains an unsupported or unsafe entry.")
        for depth in range(1, len(parts) + 1):
            prefix = parts[:depth]
            key = tuple(p.lower() for p in prefix)
            is_dir = depth < len(parts) or directory
            if key in seen and seen[key] != (prefix, is_dir):
                raise ProvisionError("Ollama ZIP contains conflicting Windows paths.")
            seen[key] = (prefix, is_dir)
        if key in explicit:
            raise ProvisionError("Ollama ZIP contains duplicate Windows paths.")
        explicit.add(key)
        if (not directory and not (mode != "vulkan" and key[:3] == ("lib", "ollama", "vulkan")) and
                not (mode != "nvidia" and key[:2] == ("lib", "ollama") and len(key) > 2 and key[2] in _CUDA_DIRS)):
            selected.append((item, parts))
    return selected


def _payload_bytes(asset: dict, mode: str) -> int:
    extra = {"nvidia": "cuda_bytes", "vulkan": "vulkan_bytes"}.get(mode)
    return asset["cpu_bytes"] + (asset[extra] if extra else 0)


def _required_payload(files: dict, arch: str, mode: str) -> None:
    cpu_dll = "ggml-cpu-x64.dll" if arch == "amd64" else "ggml-cpu.dll"
    required = {"ollama.exe", "lib/ollama/llama-server.exe", f"lib/ollama/{cpu_dll}"}
    if mode == "vulkan":
        required.add("lib/ollama/vulkan/ggml-vulkan.dll")
    if mode == "nvidia":
        required.update(f"lib/ollama/{part}/ggml-cuda.dll" for part in _CUDA_DIRS)
    if not all(name in files for name in required):
        raise ProvisionError("Managed Ollama is missing its pinned executable or runtime libraries.")


def _extract(path: Path, root: Path, asset: dict, mode: str, progress: Progress, cancel: Event) -> dict:
    files = {}
    seen = 0
    size = _payload_bytes(asset, mode)
    progress("Extracting verified Ollama files…", 0.0)
    last = time.monotonic()
    try:
        with zipfile.ZipFile(path) as archive:
            members = _members(archive, asset, mode)
            if sum(item.file_size for item, _ in members) != size:
                raise ProvisionError("Ollama ZIP does not match the pinned payload size.")
            for item, parts in members:
                _cancelled(cancel)
                target = root.joinpath(*parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                digest = hashlib.sha256()
                written = 0
                with archive.open(item) as source, target.open("xb") as dest:
                    while chunk := source.read(_CHUNK):
                        _cancelled(cancel)
                        written += len(chunk)
                        if written > item.file_size:
                            raise ProvisionError("An Ollama ZIP entry exceeded its pinned size.")
                        dest.write(chunk)
                        digest.update(chunk)
                        seen += len(chunk)
                        now = time.monotonic()
                        if now - last >= 0.2:
                            progress("Extracting verified Ollama files…", min(seen / size, 0.999))
                            last = now
                if written != item.file_size:
                    raise ProvisionError("An Ollama ZIP entry was truncated.")
                files["/".join(parts)] = [written, digest.hexdigest()]
    except (zipfile.BadZipFile, NotImplementedError, EOFError) as exc:
        raise ProvisionError("The pinned Ollama ZIP could not be safely extracted.") from exc
    return files


def _verify_install(root: Path, identity: dict, asset: dict, progress: Progress, cancel: Event) -> None:
    """Validate an existing managed install without executing or changing it."""
    try:
        _check_dir(root)
        p = root / _RECEIPT
        meta = p.lstat()
        if not stat.S_ISREG(meta.st_mode) or _is_link(meta) or meta.st_size > 65536:
            raise ValueError("invalid receipt")
        with p.open("rb") as src:
            receipt = json.loads(src.read(65537))
        if not isinstance(receipt, dict) or receipt.get("identity") != identity:
            raise ValueError("wrong release")
        files = receipt["files"]
        if not isinstance(files, dict) or not 0 < len(files) <= asset["entries"]:
            raise ValueError("invalid inventory")
        _required_payload(files, identity["arch"], identity["mode"])
        dirs = {()}
        count = 0
        for name, record in files.items():
            parts = _parts(name)
            if (not isinstance(record, list) or len(record) != 2 or type(record[0]) is not int or
                    record[0] < 0 or not isinstance(record[1], str) or not re.fullmatch(r"[0-9a-f]{64}", record[1])):
                raise ValueError("invalid file pin")
            count += record[0]
            dirs.update(parts[:i] for i in range(1, len(parts)))
        if count != _payload_bytes(asset, identity["mode"]):
            raise ValueError("wrong expanded size")
        progress("Checking existing managed Ollama files…", None)
        stack = [()]
        actual = set()
        while stack:
            for p in root.joinpath(*stack.pop()).iterdir():
                _cancelled(cancel)
                parts = p.relative_to(root).parts
                meta = p.lstat()
                if _is_link(meta):
                    raise ValueError("reparse point")
                if stat.S_ISDIR(meta.st_mode) and parts in dirs:
                    stack.append(parts)
                    continue
                name = "/".join(parts)
                if name == _RECEIPT and stat.S_ISREG(meta.st_mode):
                    continue
                if not stat.S_ISREG(meta.st_mode) or name not in files or meta.st_size != files[name][0]:
                    raise ValueError("unexpected file")
                digest = hashlib.sha256()
                with p.open("rb") as src:
                    while chunk := src.read(_CHUNK):
                        _cancelled(cancel)
                        digest.update(chunk)
                if digest.hexdigest() != files[name][1]:
                    raise ValueError("changed file")
                actual.add(name)
        if actual != set(files):
            raise ValueError("missing file")
    except ProvisionCancelled:
        raise
    except (OSError, ValueError, KeyError, RecursionError, ProvisionError) as exc:
        raise ProvisionError(f"Existing managed Ollama could not be verified; nothing was replaced: {root}") from exc


def _stage_local_release(source: Path, destination: Path, asset: dict, progress: Progress, cancel: Event) -> None:
    meta = source.lstat()
    if not stat.S_ISREG(meta.st_mode) or _is_link(meta) or meta.st_size != asset["bytes"]:
        raise ProvisionError("Choose the official Ollama ZIP for this launcher version and architecture (size mismatch).")
    digest, seen = hashlib.sha256(), 0
    progress("Verifying local Ollama ZIP…", 0.0)
    last = time.monotonic()
    with source.open("rb") as inp, destination.open("xb") as out:
        while chunk := inp.read(_CHUNK):
            _cancelled(cancel)
            seen += len(chunk)
            if seen > asset["bytes"]:
                raise ProvisionError("The local Ollama ZIP exceeded the pinned size.")
            digest.update(chunk)
            out.write(chunk)
            now = time.monotonic()
            if now - last >= 0.2:
                progress(f"Verifying local Ollama ZIP ({seen:,} / {asset['bytes']:,} bytes)…", seen / asset["bytes"])
                last = now
    if seen != asset["bytes"] or digest.hexdigest() != asset["sha256"]:
        raise ProvisionError("The local Ollama ZIP does not match the SHA-256 for this launcher version.")


def provision_ollama(data: Path, progress: Progress, cancel: Event, *, local_archive: Path | None = None,
                     offline_only: bool = False) -> Path:
    """Return the managed ollama.exe; do not start it or modify global settings."""
    _cancelled(cancel)
    info = hardware(data)
    arch = info["arch"]
    if not info["windows"] or info["windows_build"] < 19045 or arch not in {"amd64", "arm64"}:
        raise ProvisionUnavailable("Managed Ollama requires Windows 10 22H2 or newer on x64 or ARM64.")
    mode = managed_backend(info)
    try:
        release = _manifest()["ollama"]
        tag, asset = release["tag"], release["windows"][arch]
        if (not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag) or not re.fullmatch(r"[0-9a-f]{64}", asset["sha256"]) or
                not all(type(asset[k]) is int and 0 < asset[k] <= 8 * GIB
                        for k in ("bytes", "expanded_bytes", "cpu_bytes", "cuda_bytes")) or
                not 0 <= asset["vulkan_bytes"] <= 8 * GIB or
                not 0 < asset["entries"] <= 2048 or
                any(_payload_bytes(asset, m) > asset["expanded_bytes"] for m in ("nvidia", "vulkan"))):
            raise ValueError("invalid pins")
    except (KeyError, TypeError, ValueError) as exc:
        raise ProvisionError("Invalid packaged Ollama release pins.") from exc
    url = f"https://github.com/ollama/ollama/releases/download/{tag}/ollama-windows-{arch}.zip"
    identity = {"url": url, "bytes": asset["bytes"], "sha256": asset["sha256"], "arch": arch, "mode": mode}
    try:
        _cancelled(cancel)
        data = data.absolute()
        parent = data / "providers" / "ollama"
        target = parent / f"{tag}-{arch}-{mode}"
        if offline_only and not os.path.lexists(target):
            raise ProvisionUnavailable("Managed Ollama is missing. Select Install Ollama from ZIP, use an existing server, or approve online setup with Play.")
        # Never traverse links/junctions to create the managed install tree.
        for folder in (*reversed(data.parents), data, parent.parent, parent):
            _check_dir(folder, create=not offline_only)
        if os.path.lexists(target):
            _verify_install(target, identity, asset, progress, cancel)
        elif offline_only:
            raise ProvisionUnavailable("Managed Ollama is no longer present. Install Ollama from ZIP or retry setup.")
        else:
            cache = parent.parent / "downloads"
            _check_dir(cache, create=True)
            pin = f"ollama-{tag}-{arch}-{asset['sha256']}"
            archive = cache / f"{pin}.zip.part"
            with _download_lock(cache / f"{pin}.lock"):
                if os.path.lexists(target):
                    _verify_install(target, identity, asset, progress, cancel)
                else:
                    needed = _payload_bytes(asset, mode)
                    if local_archive is None:
                        cached = _cached_size(archive) or 0
                        _check_space(parent, max(0, asset["bytes"] - cached) + needed)
                        _download(url, archive, asset, progress, cancel, resume=True)
                        _check_space(parent, needed)
                    else:
                        _check_space(parent, asset["bytes"] + needed)
                    with tempfile.TemporaryDirectory(prefix=".ollama-stage-", dir=parent) as work:
                        stage = Path(work)
                        input_zip = archive
                        if local_archive is not None:
                            input_zip = stage / "local.zip"
                            _stage_local_release(local_archive, input_zip, asset, progress, cancel)
                        payload = stage / "payload"
                        payload.mkdir()
                        files = _extract(input_zip, payload, asset, mode, progress, cancel)
                        _required_payload(files, arch, mode)
                        with (payload / _RECEIPT).open("x", encoding="utf-8") as out:
                            json.dump({"identity": identity, "files": files}, out, sort_keys=True)
                        _cancelled(cancel)
                        if os.path.lexists(target):
                            raise ProvisionError("Another Ollama setup created the target; retry to verify it.")
                        payload.rename(target)  # atomic on the same volume
                    if local_archive is None:
                        try:
                            archive.unlink()
                        except OSError:
                            progress("Ollama is installed. The verified download remains in the setup cache.", None)
    except OSError as exc:
        raise ProvisionError(f"Could not install Ollama in the NEXUS data folder: {exc}") from exc
    progress("Managed Ollama is ready to start.", 1.0)
    return target / "ollama.exe"


def provision_comfy(data: Path, progress: Progress, cancel: Event) -> Path:
    """Optional: fail closed until a full backend-compatible payload is pinned."""
    _cancelled(cancel)
    # The backend expects these exact layout/wiring choices; a stock portable
    # archive does not provide all of them. Do not auto-adopt the host install.
    raise ProvisionUnavailable("Automatic ComfyUI setup is unavailable: no verified portable bundle includes "
                               "the required Qwen-Image 2.1 weights and GGUF node. Images are optional.")
