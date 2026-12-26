"""Optional guided ComfyUI setup for NEXUS illustrations (Windows).

Detects and reuses an existing portable ComfyUI, or installs the pinned
official portable build (NVIDIA or AMD), the pinned ComfyUI-GGUF node and the
three model files NEXUS's Qwen-Image 2.1 workflow uses. Every download is
pinned by exact size and SHA-256, resumes after interruption, and reports
real progress. Offline intake uses only pinned local files for missing parts.
Nothing here starts a render; NEXUS verifies generation itself.

AMD: the official ComfyUI AMD portable build (ROCm) is used for Radeon GPUs
such as the RX 9070 XT. NEXUS has not verified it on AMD hardware.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.request
import zipfile
from threading import Event
from typing import Callable

Progress = Callable[[str, float | None], None]
GIB = 1 << 30

SEVEN_ZIP = {"url": "https://github.com/ip7z/7zip/releases/download/26.06/7zr.exe", "bytes": 600064,
             "sha256": "e80db2dad715a6c5adabe292d31ed54e11f4e9b99ca349827b50573b175891bc"}
PORTABLE = {
    "nvidia": {"url": "https://github.com/Comfy-Org/ComfyUI/releases/download/v0.46.0/ComfyUI_windows_portable_nvidia.7z",
               "bytes": 2085169944, "sha256": "6a5255c7ec01fdc54bdbd8e4507073cf6acda2fbeea74ae1829a50681af5fac6"},
    "amd": {"url": "https://github.com/Comfy-Org/ComfyUI/releases/download/v0.46.0/ComfyUI_windows_portable_amd.7z",
            "bytes": 1702415528, "sha256": "00f42ed58381e194892b74e9085d4d5666fac1aab8f021094c3a745e9b52ad97"},
}
GGUF_NODE = {"url": "https://codeload.github.com/city96/ComfyUI-GGUF/zip/373048b8403a7820620065210a691263d4da0a61",
             "bytes": 38557, "sha256": "692c367072b6c1ec87ac9f3410c8e2563dfb8c0bb7f4abead09a8d6515c67169",
             "root": "ComfyUI-GGUF-373048b8403a7820620065210a691263d4da0a61"}
GGUF_PACKAGE = "gguf==0.19.0"
GGUF_WHEEL = {"filename": "gguf-0.19.0-py3-none-any.whl", "bytes": 118475,
              "sha256": "70bcd10edfe697fb2dad6e40af2234b9d8ece9a41a99761405121ebda1c3c1cd"}
MODELS = (
    ("diffusion_models", "qwen-image-2.1-UC-Q8_0.gguf",
     "https://huggingface.co/bytehackr/Qwen-Image-2.1-Uncensored-GGUF/resolve/main/qwen-image-2.1-UC-Q8_0.gguf",
     7591557920, "cde456c72ea3ecebfc1be783300e972711d875e0c5f1bed33d42b66b156affa8"),
    ("text_encoders", "qwen3vl_8b_int8_convrot.safetensors",
     "https://huggingface.co/Comfy-Org/Qwen3-VL/resolve/main/text_encoders/qwen3vl_8b_int8_convrot.safetensors",
     9350798360, "8bfd0f6e12abf2d2d697ecc888e5e90b0d6741d6708f05799f53afa560452e8f"),
    ("vae", "qwen_image_2.1_vae_bf16.safetensors",
     "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/vae/qwen_image_2.1_vae_bf16.safetensors",
     675509688, "bb21f7473051e1ac368515dd3f2e15cd44d7a11748ee8823e1ddca3e4876b7c9"),
)
_CHUNK = 4 << 20
_HOSTS = ("https://github.com/", "https://codeload.github.com/", "https://huggingface.co/")
_NODE_MAX_BYTES = 16 << 20
_WINDOWS_DEVICE = re.compile(r"(?i)(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])")


class SetupError(RuntimeError):
    """Shown to the user; nothing half-installed is reported as ready."""


def _cancelled(cancel: Event) -> None:
    if cancel.is_set():
        raise SetupError("Image setup cancelled. Installed files and partial downloads are kept.")


def inspect(folder: Path) -> dict:
    """What a candidate ComfyUI folder has, without starting anything."""
    folder = Path(folder)
    comfy = folder / "ComfyUI"
    have = {name: (comfy / "models" / sub / name).is_file() and (comfy / "models" / sub / name).stat().st_size == size
            for sub, name, _, size, _ in MODELS}
    return {"folder": str(folder),
            "portable": (folder / "python_embeded" / "python.exe").is_file() and (comfy / "main.py").is_file(),
            "gguf_node": (comfy / "custom_nodes" / "ComfyUI-GGUF" / "nodes.py").is_file(),
            "models": have, "ready": all(have.values())}


def candidates(extra: tuple | list = ()) -> list[Path]:
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    found = [Path(p) for p in extra if p]
    found += [home / "ComfyUI_windows_portable", home / "Desktop" / "ComfyUI_windows_portable"]
    for drive in "CDEF":
        base = Path(f"{drive}:/")
        if base.exists():
            found += [base / name for name in ("AI", "ComfyUI_windows_portable", "ComfyUI")]
    out, seen = [], set()
    for p in found:
        key = str(p).casefold()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def detect(extra: tuple | list = ()) -> list[dict]:
    """Existing portable installs, best (most complete) first."""
    rows = [inspect(p) for p in candidates(extra)]
    rows = [r for r in rows if r["portable"]]
    return sorted(rows, key=lambda r: (not r["ready"], not r["gguf_node"], -sum(r["models"].values())))


def required_bytes(folder: Path, gpu: str) -> tuple[int, int]:
    """(download bytes still needed, free bytes to have available)."""
    state = inspect(folder)
    download = 0 if state["portable"] else PORTABLE[gpu]["bytes"] + SEVEN_ZIP["bytes"]
    download += 0 if state["gguf_node"] else GGUF_NODE["bytes"]
    download += sum(size for (sub, name, _, size, _), ok in zip(MODELS, state["models"].values()) if not ok)
    extracted = 0 if state["portable"] else 6 * GIB  # portable archive expands to about 6 GB
    return download, download + extracted + GIB


def _sha256(path: Path, cancel: Event, progress: Progress | None = None, label: str = "") -> str:
    digest, size, done = hashlib.sha256(), path.stat().st_size, 0
    with path.open("rb") as stream:
        while chunk := stream.read(_CHUNK):
            _cancelled(cancel)
            digest.update(chunk)
            done += len(chunk)
            if progress and size:
                progress(f"Verifying {label}…", done / size)
    return digest.hexdigest()


def download(url: str, target: Path, size: int, sha256: str, progress: Progress, cancel: Event, label: str) -> Path:
    """Resumable, pinned download; the final file appears only after verification."""
    if not url.startswith(_HOSTS):
        raise SetupError("Unexpected download host.")
    _local_directory(target.parent, create=True)
    existing = _local_size(target)
    if existing is not None:
        if existing == size and _sha256(target, cancel, progress, label) == sha256:
            return target
        raise SetupError(f"Setup will not replace the existing {label}; choose another folder or move the file aside.")
    part = target.with_name(target.name + ".part")
    have = _local_size(part) or 0
    if have > size:
        part.unlink()
        have = 0
    attempts = 0
    while have < size:
        _cancelled(cancel)
        request = urllib.request.Request(url, headers={"User-Agent": "NEXUS-Dungeon-setup", **({"Range": f"bytes={have}-"} if have else {})})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                if have and response.status != 206:
                    have = 0  # server ignored the range: restart cleanly
                    part.unlink(missing_ok=True)
                with part.open("ab") as out:
                    last = 0.0
                    while chunk := response.read(_CHUNK):
                        _cancelled(cancel)
                        out.write(chunk)
                        have += len(chunk)
                        if have > size:
                            raise SetupError(f"{label} is larger than the pinned size; download refused.")
                        now = time.monotonic()
                        if now - last > 0.3:
                            progress(f"Downloading {label} — {have / GIB:.2f} of {size / GIB:.2f} GB", have / size)
                            last = now
        except (OSError, TimeoutError) as error:
            attempts += 1
            if attempts > 5:
                raise SetupError(f"Download of {label} kept failing ({error}). Try again later; it resumes.") from None
            time.sleep(min(30, 2 ** attempts))
    if _sha256(part, cancel, progress, label) != sha256:
        part.unlink()
        raise SetupError(f"{label} did not match its pinned checksum and was discarded.")
    _activate_local(part, target, cancel)
    part.unlink(missing_ok=True)
    return target


def _extracted(staging: Path) -> Path | None:
    if not staging.is_dir():
        return None
    for p in (staging, *staging.iterdir()):
        if p.is_dir() and (p / "python_embeded" / "python.exe").is_file() and (p / "ComfyUI" / "main.py").is_file():
            return p
    return None


def _move_into_place(source: Path, folder: Path, cancel: Event) -> None:
    """Rename the extracted tree; antivirus often holds fresh files briefly, so
    retry, then fall back to a copy (the source is only removed afterwards)."""
    folder.parent.mkdir(parents=True, exist_ok=True)
    for delay in (0, 2, 4, 8, 15, 30):
        _cancelled(cancel)
        time.sleep(delay)
        try:
            if folder.exists() and not any(folder.iterdir()):
                folder.rmdir()
            os.replace(source, folder)
            return
        except PermissionError:
            continue
    shutil.copytree(source, folder, dirs_exist_ok=True)


def _is_link(meta: os.stat_result) -> bool:
    return stat.S_ISLNK(meta.st_mode) or bool(getattr(meta, "st_file_attributes", 0) & 0x400)


def _local_directory(path: Path, *, create: bool = False) -> bool:
    """Check every existing parent without following symlinks or Windows junctions."""
    for directory in (*reversed(path.parents), path):
        try:
            meta = directory.lstat()
        except FileNotFoundError:
            if not create:
                return False
            directory.mkdir(exist_ok=True)
            meta = directory.lstat()
        if not stat.S_ISDIR(meta.st_mode) or _is_link(meta):
            raise SetupError(f"Expected a regular folder, not a link or junction: {directory}")
    return True


def _local_size(path: Path) -> int | None:
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(meta.st_mode) or _is_link(meta):
        raise SetupError(f"Expected a regular file, not a link: {path}")
    return meta.st_size


def _local_source(directory: Path, name: str, size: int) -> Path:
    source = directory / name
    actual = _local_size(source)
    if actual is None:
        raise SetupError(f"Missing local file: {name}. Add the pinned release file and retry (nothing is downloaded).")
    if actual != size:
        raise SetupError(f"{name} does not match the pinned size ({size:,} bytes). Choose the exact release file.")
    return source


def _check_local_space(directory: Path, size: int) -> None:
    if size and shutil.disk_usage(directory).free < size:
        raise SetupError(f"Offline image setup needs {size:,} free bytes in {directory}.")


def _stage_local(source: Path, target: Path, size: int, sha: str, progress: Progress, cancel: Event) -> None:
    """Copy to private staging and hash the exact bytes that can be activated."""
    digest, done = hashlib.sha256(), 0
    label = f"Verifying local {source.name}…"
    _cancelled(cancel)
    progress(label, 0.0)
    with source.open("rb") as inp, target.open("xb") as out:
        while chunk := inp.read(_CHUNK):
            _cancelled(cancel)
            done += len(chunk)
            if done > size:
                raise SetupError(f"{source.name} exceeded its pinned size.")
            digest.update(chunk)
            out.write(chunk)
            progress(label, done / size)
    if done != size or digest.hexdigest() != sha:
        raise SetupError(f"{source.name} does not match its pinned size or SHA-256. The source was not changed.")
    _cancelled(cancel)


def _activate_local(source: Path, target: Path, cancel: Event) -> None:
    _cancelled(cancel)
    _local_directory(target.parent)
    if os.path.lexists(target):
        raise SetupError(f"Setup will not replace existing files: {target}. Retry to check what is still missing.")
    if os.name == "nt" or source.is_dir():
        source.rename(target)  # Windows rename cannot replace the destination.
    else:
        os.link(source, target)  # no-clobber file publication on other platforms


def offline_filenames(gpu: str | None = None) -> tuple[str, ...]:
    """Candidate filenames for the picker; only those actually missing are required."""
    if gpu is not None and gpu not in PORTABLE:
        raise SetupError("Choose NVIDIA or AMD.")
    portable = PORTABLE.values() if gpu is None else (PORTABLE[gpu],)
    return ("7zr.exe", *(pin["url"].rsplit("/", 1)[-1] for pin in portable),
            f"{GGUF_NODE['root']}.zip", GGUF_WHEEL["filename"], *(model[1] for model in MODELS))


def _extract_node(zip_path: Path, tree: Path, cancel: Event) -> None:
    """Extract into an owned tree, with Windows path semantics even off Windows."""
    with zipfile.ZipFile(zip_path) as archive:
        members = archive.infolist()
        if len(members) > 1024 or sum(item.file_size for item in members) > _NODE_MAX_BYTES:
            raise SetupError("The ComfyUI-GGUF ZIP exceeds its extraction limits.")
        seen, entries = {}, set()
        for item in members:
            _cancelled(cancel)
            directory = item.is_dir()
            name = item.orig_filename.removesuffix("/") if directory else item.orig_filename
            root, *parts = name.split("/")
            if root != GGUF_NODE["root"] or len(name) > 220 or len(parts) > 12 or any(
                not re.fullmatch(r"[A-Za-z0-9_.+() -]{1,100}", part) or part.endswith((".", " "))
                or _WINDOWS_DEVICE.fullmatch(part.partition(".")[0].rstrip(" ")) for part in parts
            ):
                raise SetupError("The ComfyUI-GGUF ZIP contains an unsafe Windows path.")
            file_type = stat.S_IFMT(item.external_attr >> 16)
            if (item.flag_bits & 1 or item.external_attr & 0x400
                    or file_type not in (0, stat.S_IFDIR if directory else stat.S_IFREG)
                    or (directory and item.file_size) or (not parts and not directory)):
                raise SetupError("The ComfyUI-GGUF ZIP contains an unsafe entry.")
            key = tuple(p.casefold() for p in parts)
            for depth in range(1, len(parts) + 1):
                parent = key[:depth]
                kind = (parts[:depth], depth < len(parts) or directory)
                if parent in seen and seen[parent] != kind:
                    raise SetupError("The ComfyUI-GGUF ZIP contains conflicting Windows paths.")
                seen[parent] = kind
            if key in entries:
                raise SetupError("The ComfyUI-GGUF ZIP contains duplicate paths.")
            entries.add(key)
            target = tree.joinpath(*parts)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst, _CHUNK)
        if not (tree / "nodes.py").is_file():
            raise SetupError("The ComfyUI-GGUF ZIP is missing nodes.py.")


def _install_local_node(node: Path, archive: Path, progress: Progress, cancel: Event) -> None:
    _local_directory(node.parent, create=True)
    with tempfile.TemporaryDirectory(prefix=".nexus-node-", dir=node.parent) as work:
        staged, tree = Path(work) / archive.name, Path(work) / "node"
        _stage_local(archive, staged, GGUF_NODE["bytes"], GGUF_NODE["sha256"], progress, cancel)
        tree.mkdir()
        try:
            _extract_node(staged, tree, cancel)
        except (zipfile.BadZipFile, NotImplementedError, EOFError) as exc:
            raise SetupError("The ComfyUI-GGUF ZIP could not be safely extracted.") from exc
        _cancelled(cancel)
        if _local_directory(node) and not any(node.iterdir()):
            node.rmdir()
        _activate_local(tree, node, cancel)


def _missing_local_models(folder: Path, local_dir: Path, progress: Progress,
                          cancel: Event) -> list[tuple[Path, Path, int, str]]:
    missing = []
    for sub, name, _, size, sha in MODELS:
        _cancelled(cancel)
        target = folder / "ComfyUI" / "models" / sub / name
        actual = _local_size(target) if _local_directory(target.parent) else None
        if actual is None:
            missing.append((target, _local_source(local_dir, name, size), size, sha))
        elif actual != size or _sha256(target, cancel, progress, name) != sha:
            raise SetupError(f"Existing {name} does not match the pinned file. Nothing was replaced; move it aside and retry.")
    return missing


def _looks_portable(folder: Path) -> bool:
    return all(_local_directory(p.parent) and _local_size(p) is not None for p in (
        folder / "python_embeded" / "python.exe", folder / "ComfyUI" / "main.py",
    ))


def _extract_local_portable(seven: Path, archive: Path, output: Path, cancel: Event) -> None:
    """Run only the copied, SHA-verified extractor on the copied, pinned archive."""
    _cancelled(cancel)
    deadline = time.monotonic() + 20 * 60
    command = [str(seven), "x", "-y", f"-o{output}", str(archive)]
    with subprocess.Popen(command, cwd=seven.parent, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
        try:
            while child.poll() is None:
                if cancel.wait(0.1):
                    _cancelled(cancel)
                if time.monotonic() >= deadline:
                    raise SetupError("ComfyUI archive extraction took too long. Try again on a local drive.")
            if child.returncode:
                raise SetupError("The pinned ComfyUI portable archive could not be extracted.")
        finally:
            if child.poll() is None:
                child.kill()
    _cancelled(cancel)


def _local_portable_payload(output: Path, cancel: Event) -> Path:
    stack = [output]
    while stack:
        for path in stack.pop().iterdir():
            _cancelled(cancel)
            meta = path.lstat()
            if _is_link(meta) or not (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode)):
                raise SetupError("The ComfyUI archive produced an unsafe file or link.")
            if stat.S_ISDIR(meta.st_mode):
                stack.append(path)
    portable = _extracted(output)
    if portable is None:
        raise SetupError("The ComfyUI archive is missing the portable Python or ComfyUI main.py.")
    return portable


def _install_local_portable(folder: Path, gpu: str | None, local_dir: Path, progress: Progress, cancel: Event) -> None:
    if folder.exists() and any(folder.iterdir()):
        raise SetupError("Choose an empty folder for a new ComfyUI installation (or an existing portable ComfyUI).")
    if gpu not in PORTABLE:
        raise SetupError("Choose NVIDIA or AMD for a new portable ComfyUI installation.")
    pin = PORTABLE[gpu]
    seven = _local_source(local_dir, "7zr.exe", SEVEN_ZIP["bytes"])
    archive = _local_source(local_dir, pin["url"].rsplit("/", 1)[-1], pin["bytes"])
    _local_directory(folder.parent, create=True)
    _check_local_space(folder.parent, pin["bytes"] + SEVEN_ZIP["bytes"] + 6 * GIB)
    with tempfile.TemporaryDirectory(prefix=".nexus-portable-", dir=folder.parent) as work:
        stage = Path(work)
        stage_seven, stage_archive = stage / seven.name, stage / archive.name
        _stage_local(seven, stage_seven, SEVEN_ZIP["bytes"], SEVEN_ZIP["sha256"], progress, cancel)
        _stage_local(archive, stage_archive, pin["bytes"], pin["sha256"], progress, cancel)
        output = stage / "expanded"
        output.mkdir()
        progress("Extracting verified local ComfyUI archive…", None)
        _extract_local_portable(stage_seven, stage_archive, output, cancel)
        portable = _local_portable_payload(output, cancel)
        _complete_local_portable(portable, local_dir, progress, cancel)
        _cancelled(cancel)
        if _local_directory(folder) and not any(folder.iterdir()):
            folder.rmdir()
        _activate_local(portable, folder, cancel)


def _gguf_ready(python: Path, cancel: Event) -> bool:
    _cancelled(cancel)
    probe = subprocess.run([str(python), "-I", "-B", "-c", "import gguf"], capture_output=True,
                           timeout=30, cwd=python.parent, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    _cancelled(cancel)
    return probe.returncode == 0


def _install_local_gguf(python: Path, local_dir: Path, progress: Progress, cancel: Event) -> None:
    if _gguf_ready(python, cancel):
        return
    source = _local_source(local_dir, GGUF_WHEEL["filename"], GGUF_WHEEL["bytes"])
    _check_local_space(python.parent, GGUF_WHEEL["bytes"] + (4 << 20))
    with tempfile.TemporaryDirectory(prefix=".nexus-wheel-", dir=python.parent) as work:
        wheel = Path(work) / source.name
        _stage_local(source, wheel, GGUF_WHEEL["bytes"], GGUF_WHEEL["sha256"], progress, cancel)
        # Never read pip configuration, resolve dependencies or use an index.
        env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PIP_")}
        env["PIP_CONFIG_FILE"] = os.devnull
        progress("Installing the verified local GGUF wheel…", None)
        _cancelled(cancel)
        result = subprocess.run([str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                                 "--no-input", "install", "--no-index", "--no-deps", "--no-cache-dir", str(wheel)],
                                capture_output=True, timeout=120, cwd=python.parent, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode or not _gguf_ready(python, cancel):
            raise SetupError("ComfyUI's Python could not use the pinned local gguf wheel. "
                             "Use a portable runtime with working pip, NumPy, PyYAML, requests and tqdm; nothing was downloaded.")


def _complete_local_portable(folder: Path, local_dir: Path, progress: Progress, cancel: Event) -> None:
    comfy, python = folder / "ComfyUI", folder / "python_embeded" / "python.exe"
    node = comfy / "custom_nodes" / "ComfyUI-GGUF"
    node_exists = _local_directory(node)
    node_zip = None
    if not node_exists or _local_size(node / "nodes.py") is None:
        if node_exists and any(node.iterdir()):
            raise SetupError(f"Existing ComfyUI-GGUF folder is incomplete. Move it aside and retry: {node}")
        node_zip = _local_source(local_dir, f"{GGUF_NODE['root']}.zip", GGUF_NODE["bytes"])
    missing = _missing_local_models(folder, local_dir, progress, cancel)
    node_bytes = GGUF_NODE["bytes"] + _NODE_MAX_BYTES if node_zip else 0
    _check_local_space(folder, sum(size for _, _, size, _ in missing) + node_bytes)
    _install_local_gguf(python, local_dir, progress, cancel)
    if node_zip is not None:
        _install_local_node(node, node_zip, progress, cancel)
    for target, source, size, sha in missing:
        _local_directory(target.parent, create=True)
        with tempfile.TemporaryDirectory(prefix=".nexus-model-", dir=target.parent) as work:
            staged = Path(work) / target.name
            _stage_local(source, staged, size, sha, progress, cancel)
            _activate_local(staged, target, cancel)


def _offline_install(folder: Path, gpu: str | None, local_dir: Path, progress: Progress, cancel: Event) -> dict:
    _cancelled(cancel)
    folder = Path(os.path.abspath(folder))
    local_dir = Path(os.path.abspath(local_dir))
    try:
        if not _local_directory(local_dir):
            raise SetupError("Choose the folder containing your local ComfyUI release files.")
        if _looks_portable(folder):
            _complete_local_portable(folder, local_dir, progress, cancel)
        else:
            _install_local_portable(folder, gpu, local_dir, progress, cancel)
        final = inspect(folder)
        if not (final["portable"] and final["gguf_node"] and final["ready"]):
            raise SetupError("ComfyUI setup did not complete; run it again to check what is missing.")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SetupError(f"Could not complete offline ComfyUI setup: {exc}") from exc
    progress("ComfyUI files are ready. Start NEXUS, then choose Test image to verify.", 1.0)
    return final


def install(folder: Path, gpu: str | None, cache: Path, progress: Progress, cancel: Event, *,
            local_dir: Path | None = None) -> dict:
    """Complete a portable ComfyUI; local_dir selects offline-only intake, never downloads."""
    if local_dir is not None:
        return _offline_install(folder, gpu, local_dir, progress, cancel)
    if gpu not in PORTABLE:
        raise SetupError("Choose NVIDIA or AMD.")
    folder = Path(folder)
    state = inspect(folder)
    need_download, need_free = required_bytes(folder, gpu)
    anchor = folder
    while not anchor.exists() and anchor.parent != anchor:
        anchor = anchor.parent
    if shutil.disk_usage(anchor).free < need_free:
        raise SetupError(f"Not enough free space: about {need_free / GIB:.0f} GB is needed on {anchor.drive or anchor}.")
    cache.mkdir(parents=True, exist_ok=True)
    if not state["portable"]:
        if folder.exists() and any(folder.iterdir()):
            raise SetupError("Choose an empty folder for a new ComfyUI installation (or an existing ComfyUI folder).")
        seven = download(SEVEN_ZIP["url"], cache / "7zr.exe", SEVEN_ZIP["bytes"], SEVEN_ZIP["sha256"], progress, cancel, "7-Zip extractor")
        pinned = PORTABLE[gpu]
        archive = download(pinned["url"], cache / Path(pinned["url"]).name, pinned["bytes"], pinned["sha256"], progress, cancel,
                           f"ComfyUI portable ({gpu.upper()})")
        staging = folder.with_name(folder.name + ".extracting")
        inner = _extracted(staging)
        if inner is None:  # a finished extraction from an interrupted run is reused
            shutil.rmtree(staging, ignore_errors=True)
            progress("Extracting ComfyUI (this takes a few minutes)…", None)
            result = subprocess.run([str(seven), "x", "-y", f"-o{staging}", str(archive)], stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            inner = _extracted(staging)
            if result.returncode != 0 or inner is None:
                raise SetupError("ComfyUI archive could not be extracted.")
        progress("Moving ComfyUI into place…", None)
        _move_into_place(inner, folder, cancel)
        shutil.rmtree(staging, ignore_errors=True)
    comfy = folder / "ComfyUI"
    python = folder / "python_embeded" / "python.exe"
    node = comfy / "custom_nodes" / "ComfyUI-GGUF"
    if not (node / "nodes.py").is_file():
        archive = download(GGUF_NODE["url"], cache / "ComfyUI-GGUF.zip", GGUF_NODE["bytes"], GGUF_NODE["sha256"], progress, cancel,
                           "ComfyUI-GGUF node")
        with zipfile.ZipFile(archive) as bundle:
            for member in bundle.infolist():
                name = member.filename
                if not name.startswith(GGUF_NODE["root"] + "/") or ".." in Path(name).parts:
                    continue
                relative = name[len(GGUF_NODE["root"]) + 1:]
                if not relative:
                    continue
                destination = node / relative
                if member.is_dir():
                    destination.mkdir(parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(bundle.read(member))
    probe = subprocess.run([str(python), "-s", "-c", "import gguf"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if probe.returncode != 0:
        progress("Installing the GGUF loader package…", None)
        result = subprocess.run([str(python), "-s", "-m", "pip", "install", "--disable-pip-version-check", "--no-warn-script-location",
                                 GGUF_PACKAGE], capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if result.returncode != 0:
            raise SetupError("Could not install the gguf package into ComfyUI's Python.")
    for sub, name, url, size, sha in MODELS:
        download(url, comfy / "models" / sub / name, size, sha, progress, cancel, name)
    final = inspect(folder)
    if not (final["portable"] and final["gguf_node"] and final["ready"]):
        raise SetupError("ComfyUI setup did not complete; run it again to resume.")
    progress("ComfyUI files are ready. NEXUS will test a real image next.", 1.0)
    return final


def describe_gpu(info: dict) -> str | None:
    if info.get("nvidia_cuda"):
        return "nvidia"
    if info.get("amd_vulkan"):
        return "amd"
    return None


if __name__ == "__main__":  # diagnostic: list detected installs
    print(json.dumps(detect(), indent=2))
