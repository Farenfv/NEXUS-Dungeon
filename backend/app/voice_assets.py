"""Explicit, stdlib-only provisioning for pinned Kokoro and eSpeak NG assets.

Importing this file (including by path from the launcher) does not import the
app, initialize sherpa-onnx, create directories, or access the network.
"""

import bz2
import hashlib
import http.client
import os
import re
import shutil
import ssl
import stat
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from threading import Event
from urllib import error, parse, request

MODEL_NAME = "kokoro-multi-lang-v1_0"
# k2-fsa/sherpa-onnx tts-models release asset 677610079 (fp32). The int8 build
# measured ~1.4x real time on x86 CPU (too slow for gapless playback); fp32 ~0.4x.
# The tag can move; the byte count and SHA-256 below, not the tag or response
# metadata, are the pin.
ARCHIVE_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{MODEL_NAME}.tar.bz2"
ARCHIVE_BYTES = 349_886_476
ARCHIVE_SHA256 = "60703707bc05ccd48d60e1eb723f38b07d6e474795a0b6a588d7220400e0f7a4"
MODEL_BYTES = 401_239_297
MIN_FREE_BYTES = ARCHIVE_BYTES + MODEL_BYTES + 16 * 1024**2  # staging + filesystem overhead
_INVENTORY_SHA256 = "a9b55979093bf399335dfd0e974d2ea4a093124e92d2d519d7550a7eca696c8d"
ESPEAK_MSI_URL = "https://github.com/espeak-ng/espeak-ng/releases/download/1.52.0/espeak-ng.msi"
ESPEAK_MSI_BYTES = 12_765_862
ESPEAK_MSI_SHA256 = "7f673c709ea5dd579d3b5ebb98688cc575328a6ab7438d2bc405b88cedaeafb9"
_ESPEAK_BYTES = 24_495_271
# Digest of the full administrative payload (paths, sizes and file hashes).
_ESPEAK_TREE_SHA256 = "6a346cb2002f0b83748238e1019a011274ebd396113033a5eaa71d281645d875"
ESPEAK_MIN_FREE_BYTES = ESPEAK_MSI_BYTES + _ESPEAK_BYTES + 16 * 1024**2
_MSI_TIMEOUT = 90
_MARKER = ".nexus-archive-sha256"
_MAX_ENTRIES = 512
_MAX_DEPTH = 8
_CHUNK = 256 * 1024
_IO_TIMEOUT = 12
_DOWNLOAD_TIMEOUT = 300
_SAFE_PART = re.compile(r"[A-Za-z0-9_.! -]{1,100}")
_RESERVED = re.compile(r"CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9]", re.IGNORECASE)


class VoiceAssetError(RuntimeError):
    """Provisioning could not complete; the caller can offer Retry."""


class InstallCancelled(VoiceAssetError):
    """The cancellation event was observed before activation."""


class _InvalidDownload(VoiceAssetError):
    """Discard the current pin's partial so Retry starts cleanly."""


def model_root(store_dir: str | os.PathLike[str]) -> Path:
    """Return the expected model directory without creating or reading it."""
    return Path(store_dir) / "voice-models" / MODEL_NAME


def phonemizer_root(store_dir: str | os.PathLike[str]) -> Path:
    return Path(store_dir) / "voice" / "espeak-ng"


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _plain_dir(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISDIR(info.st_mode) and not _is_link(info)


def _check_directory_chain(path: Path, *, missing_ok: bool = False) -> None:
    path = path.absolute()  # Do not resolve links before inspecting them.
    if ".." in path.parts:
        raise VoiceAssetError("The voice asset store path must not contain '..'.")
    for part in (*reversed(path.parents), path):
        try:
            ordinary = _plain_dir(part)
        except FileNotFoundError:
            if missing_ok:
                return
            raise
        if not ordinary:
            raise VoiceAssetError("The voice asset store must use ordinary directories, not links or reparse points.")


def _inventory(root: Path, *, ignore_marker: bool = False) -> list[tuple[str, os.stat_result]] | None:
    rows = []
    pending = [(root, "", 0)]
    while pending:
        path, prefix, depth = pending.pop()
        with os.scandir(path) as entries:
            for entry in entries:
                if ignore_marker and not prefix and entry.name == _MARKER:
                    continue
                if len(rows) >= _MAX_ENTRIES or depth >= _MAX_DEPTH:
                    return None
                name = prefix + entry.name
                info = entry.stat(follow_symlinks=False)
                if _is_link(info) or not _SAFE_PART.fullmatch(entry.name):
                    return None
                if stat.S_ISDIR(info.st_mode):
                    pending.append((Path(entry.path), name + "/", depth + 1))
                elif stat.S_ISREG(info.st_mode):
                    if info.st_nlink > 1:
                        return None
                else:
                    return None
                rows.append((name, info))
    return sorted(rows)


def _matches_inventory(root: Path) -> bool:
    """Compare the complete pinned path/length inventory without rereading weights."""
    rows = _inventory(root, ignore_marker=True)
    if rows is None:
        return False
    inventory = "".join(f"{info.st_size if stat.S_ISREG(info.st_mode) else -1} {name}\n" for name, info in rows)
    return hashlib.sha256(inventory.encode("ascii")).hexdigest() == _INVENTORY_SHA256


def _marker_bytes() -> bytes:
    return (ARCHIVE_SHA256 + "\n").encode("ascii")


def _is_ready(root: Path) -> bool:
    try:
        _check_directory_chain(root)
        marker = root / _MARKER
        info = marker.lstat()
        expected = _marker_bytes()
        if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size != len(expected):
            return False
        with marker.open("rb") as src:
            if src.read(len(expected) + 1) != expected:
                return False
        return _matches_inventory(root)
    except (OSError, VoiceAssetError):
        return False


def ready(store_dir: str | os.PathLike[str]) -> bool:
    """Read-only readiness: verified-install marker and complete path/size inventory."""
    return _is_ready(model_root(store_dir))


def _check_cancel(cancel: Event) -> None:
    if cancel.is_set():
        raise InstallCancelled("Voice asset installation cancelled.")


class _ReleaseRedirect(request.HTTPRedirectHandler):
    max_redirections = max_repeats = 1

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # GitHub sends the public asset through a signed release CDN URL.
        target = parse.urlsplit(newurl)
        if target.scheme != "https" or target.netloc.lower() != "release-assets.githubusercontent.com":
            fp.close()
            raise VoiceAssetError("GitHub returned an unexpected model download redirect.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_release(url, *, offset=0):
    opener = request.build_opener(request.ProxyHandler({}), _ReleaseRedirect(),
                                  request.HTTPSHandler(context=ssl.create_default_context()))
    headers = {"User-Agent": "NEXUS-Dungeon-Voice-Assets", "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    req = request.Request(url, headers=headers)
    return opener.open(req, timeout=_IO_TIMEOUT)


def _open_archive(*, offset=0):
    return _open_release(ARCHIVE_URL, offset=offset)


def _open_espeak(*, offset=0):
    return _open_release(ESPEAK_MSI_URL, offset=offset)


def _model_download(parent: Path) -> Path:
    return parent / f".download-{ARCHIVE_BYTES}-{ARCHIVE_SHA256}-{MODEL_NAME}.tar.bz2"


def _espeak_download(parent: Path) -> Path:
    return parent / f".download-{ESPEAK_MSI_BYTES}-{ESPEAK_MSI_SHA256}-espeak-ng.msi"


def _partial_size(path: Path) -> int | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise VoiceAssetError("The voice download cache must use ordinary files, not links or reparse points.")
    return info.st_size


def _cached_bytes(path: Path | None, size: int) -> int:
    """Read-only estimate. Cache contents are not trusted or hashed until install."""
    if path is None:
        return 0
    try:
        _check_directory_chain(path.parent)
        count = _partial_size(path) or 0
        return count if count <= size else 0
    except (OSError, VoiceAssetError):
        return 0


def _remove_download(path: Path | None) -> None:
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass  # Cleanup must not mask the provisioning result.


def _response_header(headers, key: str) -> str | None:
    values = headers.get_all(key, [])
    if len(values) > 1:
        raise _InvalidDownload(f"Unexpected duplicate {key} in the download. Retry setup to start again.")
    return values[0] if values else None


def _download(path: Path, progress: Callable[[str, float], None], cancel: Event, *,
              open_asset, name: str, size: int, sha256: str) -> None:
    """Write only under the component's store lock; verify before extraction."""
    digest = hashlib.sha256()
    count = 0
    deadline = time.monotonic() + _DOWNLOAD_TIMEOUT

    def check_time():
        _check_cancel(cancel)
        if time.monotonic() >= deadline:
            raise VoiceAssetError(f"{name} download timed out. Retry setup to resume.")

    def report(action="Downloading"):
        progress(f"{action} {name} ({count:,} / {size:,} bytes)", 0.70 * count / size)

    def receive(dst):
        nonlocal count, digest
        offset = count
        check_time()
        try:
            response = open_asset(offset=offset) if offset else open_asset()
        except error.HTTPError as exc:
            exc.close()
            _check_cancel(cancel)
            if offset and exc.code == 416:
                raise _InvalidDownload(f"{name} server rejected the saved byte range. Retry setup to start again.") from None
            raise VoiceAssetError(f"{name} download failed (HTTP {exc.code}). Check connectivity and retry setup.") from None
        except (OSError, http.client.HTTPException):
            _check_cancel(cancel)
            raise VoiceAssetError(f"Could not connect for the {name} download. Retry setup to resume.") from None
        with response as src:
            check_time()
            content_range = _response_header(src.headers, "Content-Range")
            length = _response_header(src.headers, "Content-Length")
            encoding = _response_header(src.headers, "Content-Encoding")
            if encoding is not None and encoding.lower() != "identity":
                raise _InvalidDownload(f"Unexpected {name} response encoding. Retry setup to start again.")
            if src.status == 206 and offset:
                if content_range != f"bytes {offset}-{size - 1}/{size}":
                    raise _InvalidDownload(f"Unexpected {name} Content-Range. Retry setup to start again.")
                remaining = size - offset
            elif src.status == 200 and content_range is None:
                remaining = size
            else:
                raise _InvalidDownload(f"Unexpected {name} response or byte count. Retry setup to start again.")
            if length is not None and length != str(remaining):
                raise _InvalidDownload(f"Unexpected {name} response byte count. Retry setup to start again.")

            restarting = bool(offset and src.status == 200)
            if restarting:
                # A server can ignore Range. Never append a full response.
                dst.seek(0)
                dst.truncate()
                count, digest = 0, hashlib.sha256()
            if offset:
                report("Restarting" if restarting else "Downloading")
            last = count
            while True:
                check_time()
                try:
                    block = src.read1(min(_CHUNK, size - count + 1))
                except (OSError, http.client.HTTPException):
                    _check_cancel(cancel)
                    raise VoiceAssetError(f"{name} download was interrupted. Retry setup to resume.") from None
                _check_cancel(cancel)
                if not block:
                    break
                if len(block) > size - count:
                    raise _InvalidDownload(f"{name} exceeds the pinned byte count. Retry setup to start again.")
                if dst.write(block) != len(block):
                    raise VoiceAssetError(f"Could not save all {name} download bytes. Check free disk space and retry.")
                digest.update(block)
                count += len(block)
                if count == size or count - last >= max(1, size // 100):
                    report()
                    last = count

    _check_cancel(cancel)
    existing = _partial_size(path)
    try:
        # Unbuffered writes make reported progress visible to a fresh installer
        # even when this process is terminated without Python cleanup.
        with path.open("r+b" if existing is not None else "xb", buffering=0) as dst:
            if existing:
                progress(f"Checking {existing:,} saved {name} download bytes", 0.0)
                while True:
                    check_time()
                    block = dst.read(min(_CHUNK, size - count + 1))
                    if not block:
                        break
                    count += len(block)
                    if count > size:
                        raise _InvalidDownload(f"Cached {name} exceeds the pinned byte count. Retry setup to start again.")
                    digest.update(block)
            else:
                report()
            if count < size:
                receive(dst)
            if count != size:
                raise VoiceAssetError(f"{name} does not match the pinned byte count. Retry setup to resume.")
            if digest.hexdigest() != sha256:
                raise _InvalidDownload(f"{name} does not match the pinned SHA-256. Retry setup to start again.")
            _check_cancel(cancel)
    except _InvalidDownload:
        _remove_download(path)
        raise


def _stage_local_asset(path: Path, progress: Callable[[str, float], None], cancel: Event, *,
                       name: str, size: int, sha256: str, local_file: Path) -> None:
    _check_cancel(cancel)
    try:
        info = local_file.lstat()
    except FileNotFoundError:
        raise VoiceAssetError(f"The selected folder is missing {local_file.name}.") from None
    if not stat.S_ISREG(info.st_mode) or _is_link(info) or info.st_size != size:
        raise VoiceAssetError(f"{local_file.name} is not an ordinary file with the pinned byte count.")
    label = f"Verifying local {name}"
    progress(label, 0.0)
    digest = hashlib.sha256()
    count = last = 0
    with local_file.open("rb") as src, path.open("xb") as dst:
        while block := src.read(min(_CHUNK, size - count + 1)):
            _check_cancel(cancel)
            count += len(block)
            if count > size:
                raise VoiceAssetError(f"{local_file.name} exceeds the pinned byte count.")
            digest.update(block)
            dst.write(block)
            if count - last >= max(1, size // 100):
                progress(label, 0.70 * count / size)
                last = count
    if count != size or digest.hexdigest() != sha256:
        raise VoiceAssetError(f"{local_file.name} does not match the pinned size and SHA-256.")
    _check_cancel(cancel)


class _PlainTarInfo(tarfile.TarInfo):
    @classmethod
    def frombuf(cls, buf, encoding, errors):
        member = super().frombuf(buf, encoding, errors)
        # Reject extension headers before tarfile follows them or buffers their
        # data. No links, sparse entries, devices, PAX or GNU long-name records.
        if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE):
            raise VoiceAssetError("Kokoro archive contains an unsupported member type.")
        return member


def _member_parts(name: str) -> list[str]:
    parts = name.split("/")
    if parts[0] != MODEL_NAME or len(parts) > _MAX_DEPTH + 1 or any(
        not _SAFE_PART.fullmatch(part)
        or part.endswith((".", " "))
        or _RESERVED.fullmatch(part.partition(".")[0].rstrip(" "))
        for part in parts
    ):
        raise VoiceAssetError("Kokoro archive contains an unsafe member path.")
    return parts[1:]


def _unpack(archive: Path, root: Path, progress: Callable[[str, float], None], cancel: Event) -> None:
    progress("Unpacking verified Kokoro model", 0.70)
    _check_cancel(cancel)
    seen = set()
    total = written = last = 0
    root.mkdir()
    # BZ2File + streaming tar keeps I/O bounded even for highly compressible tar
    # records. We read only ordinary members with bounded size, count and depth.
    with bz2.open(archive, "rb") as source, tarfile.open(fileobj=source, mode="r|", tarinfo=_PlainTarInfo) as tar:
        for member in tar:
            _check_cancel(cancel)
            parts = _member_parts(member.name)
            key = "/".join(parts).lower()
            if len(seen) >= _MAX_ENTRIES or key in seen or key == _MARKER:
                raise VoiceAssetError("Kokoro archive contains duplicate or too many entries.")
            seen.add(key)
            path = root.joinpath(*parts)
            if member.isdir():
                if member.size != 0:
                    raise VoiceAssetError("Kokoro archive contains a directory with a data payload.")
                path.mkdir(parents=True, exist_ok=True)
                continue
            total += member.size
            if not parts or member.size < 0 or total > MODEL_BYTES:
                raise VoiceAssetError("Expanded Kokoro archive exceeds its bounds.")
            path.parent.mkdir(parents=True, exist_ok=True)
            source_file = tar.extractfile(member)
            if source_file is None:
                raise VoiceAssetError("Kokoro archive member has no file payload.")
            with source_file as src, path.open("xb") as dst:
                remaining = member.size
                while remaining:
                    _check_cancel(cancel)
                    block = src.read(min(_CHUNK, remaining))
                    if not block:
                        raise VoiceAssetError("Kokoro archive member is truncated.")
                    dst.write(block)
                    remaining -= len(block)
                    written += len(block)
                    if written - last >= max(1, MODEL_BYTES // 100):
                        progress("Unpacking verified Kokoro model", 0.70 + 0.28 * written / MODEL_BYTES)
                        last = written
    if total != MODEL_BYTES or not _matches_inventory(root):
        raise VoiceAssetError("Kokoro archive does not match the pinned model layout.")
    (root / _MARKER).write_bytes(_marker_bytes())


@contextmanager
def _store_lock(parent: Path):
    # The zero-byte lock stays in place, but the OS releases the lock if the
    # launcher exits. Removing it could allow independent locks on two files.
    path = parent / ".install.lock"
    try:
        handle = path.open("xb")
    except FileExistsError:
        info = path.lstat()
        if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size:
            raise VoiceAssetError("The voice asset install lock is not an ordinary empty file.")
        handle = path.open("r+b")
    with handle as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise VoiceAssetError("Could not lock the voice model store; another install may be running.") from exc
        yield


def install_pinned_file(target: Path, progress, cancel: Event, *, open_asset, name: str, size: int, sha256: str) -> None:
    """Use the same bounded download and store lock for a non-archive model asset."""
    _check_cancel(cancel)
    parent = target.parent
    _check_directory_chain(parent, missing_ok=True)
    parent.mkdir(parents=True, exist_ok=True)
    _check_directory_chain(parent)
    partial = target.with_name(f".{target.name}.{size}.{sha256}.part")
    with _store_lock(parent):
        existing = _partial_size(target)
        if existing is not None:
            if existing == size:
                with target.open('rb') as handle:
                    if hashlib.file_digest(handle, 'sha256').hexdigest() == sha256:
                        return
            raise VoiceAssetError(f"Existing {name} file did not match its pin. Nothing was replaced.")
        _download(partial, progress, cancel, open_asset=open_asset, name=name, size=size, sha256=sha256)
        _check_cancel(cancel)
        # Publish without replacing an existing file, even if another process
        # ignored the setup lock and created one while this download ran.
        if os.name == 'nt':
            partial.rename(target)
        else:
            os.link(partial, target)
            partial.unlink()


def install(
    store_dir: str | os.PathLike[str],
    progress: Callable[[str, float], None],
    cancel: Event,
    *,
    local_file: Path | None = None,
) -> Path:
    """Install explicitly on a worker thread; return the ready model directory.

    Progress runs on the calling thread with a label and monotonic 0–1 fraction.
    Cancel is cooperative (socket I/O may wait for its timeout). An already
    ready model is reused offline. Only the caller chooses the data store.
    """
    _check_cancel(cancel)
    root = model_root(store_dir)
    try:
        if not _is_ready(root):
            parent = root.parent
            _check_directory_chain(root, missing_ok=True)
            parent.mkdir(parents=True, exist_ok=True)
            _check_directory_chain(parent)
            with _store_lock(parent):
                _check_cancel(cancel)
                if not _is_ready(root):
                    try:
                        existing = root.lstat()
                    except FileNotFoundError:
                        existing = None
                    if existing is not None and (not _plain_dir(root) or _inventory(root) is None):
                        raise VoiceAssetError("The model destination contains unsafe entries.")
                    cached = _model_download(parent) if local_file is None else None
                    free = MIN_FREE_BYTES - _cached_bytes(cached, ARCHIVE_BYTES)
                    if shutil.disk_usage(parent).free < free:
                        raise VoiceAssetError(f"Kokoro needs {free:,} free bytes to download and install.")
                    if cached is not None:
                        _download(cached, progress, cancel, open_asset=_open_archive,
                                  name="Kokoro voice model", size=ARCHIVE_BYTES, sha256=ARCHIVE_SHA256)
                    with tempfile.TemporaryDirectory(prefix=".install-", dir=parent) as staging:
                        workspace = Path(staging)
                        archive = cached if cached is not None else workspace / "download.tar.bz2"
                        candidate = workspace / MODEL_NAME
                        if local_file is not None:
                            _stage_local_asset(archive, progress, cancel, name="Kokoro voice model",
                                               size=ARCHIVE_BYTES, sha256=ARCHIVE_SHA256, local_file=local_file)
                        _unpack(archive, candidate, progress, cancel)
                        progress("Activating Kokoro voice model", 0.99)
                        _check_cancel(cancel)
                        # Stage and target are on the same filesystem. Only an
                        # incomplete old model is moved aside after full verification.
                        old = workspace / "previous"
                        if existing is not None:
                            root.rename(old)
                        try:
                            candidate.rename(root)
                        except OSError:
                            if existing is not None:
                                old.rename(root)
                            raise
                        _remove_download(cached)
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise VoiceAssetError(f"Could not install Kokoro voice assets: {exc}") from exc
    progress("Kokoro voice model ready", 1.0)
    return root


def _matches_espeak(root: Path, cancel: Event | None = None) -> bool:
    rows = _inventory(root)
    if rows is None or sum(info.st_size for _, info in rows if stat.S_ISREG(info.st_mode)) != _ESPEAK_BYTES:
        return False
    digest = hashlib.sha256()
    for name, info in rows:
        if cancel is not None:
            _check_cancel(cancel)
        size = info.st_size if stat.S_ISREG(info.st_mode) else -1
        digest.update(f"{size} {name}\n".encode("ascii"))
        if size >= 0:
            path = root / name
            # Windows DirEntry.stat may omit the link count.
            info = path.lstat()
            if _is_link(info) or not stat.S_ISREG(info.st_mode) or info.st_nlink > 1 or info.st_size != size:
                return False
            with path.open("rb") as src:
                data = src.read(size + 1)
            if len(data) != size:
                return False
            digest.update(hashlib.sha256(data).hexdigest().encode("ascii") + b"\n")
    return digest.hexdigest() == _ESPEAK_TREE_SHA256


def _espeak_ready(root: Path) -> bool:
    try:
        _check_directory_chain(root)
        return _matches_espeak(root)
    except (OSError, VoiceAssetError):
        return False


def pack_ready(store_dir: str | os.PathLike[str]) -> bool:
    """Read-only readiness for both optional asset trees, not the bundled runtime."""
    return ready(store_dir) and _espeak_ready(phonemizer_root(store_dir))


def _requirements(store: Path, model_missing: bool, espeak_missing: bool, *, online: bool) -> tuple[int, int]:
    model_cached = (_cached_bytes(_model_download(model_root(store).parent), ARCHIVE_BYTES)
                    if model_missing and online else 0)
    espeak_cached = (_cached_bytes(_espeak_download(phonemizer_root(store).parent), ESPEAK_MSI_BYTES)
                     if espeak_missing and online else 0)
    model_free = MIN_FREE_BYTES - model_cached if model_missing else 0
    espeak_free = ESPEAK_MIN_FREE_BYTES - espeak_cached if espeak_missing else 0
    if model_missing and espeak_missing:
        # The newly installed model takes space, but its cached archive is retired.
        espeak_free += MODEL_BYTES - model_cached
    remaining = ARCHIVE_BYTES * model_missing + ESPEAK_MSI_BYTES * espeak_missing - model_cached - espeak_cached
    return remaining, max(model_free, espeak_free)


def pack_requirements(store_dir: str | os.PathLike[str]) -> tuple[int, int]:
    """Estimate download and additional disk bytes if the saved prefix can resume."""
    store = Path(store_dir)
    return _requirements(store, not ready(store), not _espeak_ready(phonemizer_root(store)), online=True)


def _extract_msi(archive: Path, output: Path, cancel: Event) -> None:
    if os.name != "nt":
        raise VoiceAssetError("The eSpeak NG voice pack requires Windows.")
    import ctypes

    system = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemDirectoryW(system, len(system))
    if not 0 < length < len(system):
        raise VoiceAssetError("Could not locate Windows Installer.")
    exe = Path(system.value) / "msiexec.exe"
    _check_cancel(cancel)
    # /a creates an administrative image; never install or register the MSI.
    cmd = [str(exe), "/a", str(archive), "/qn", "/norestart", f"TARGETDIR={output}"]
    deadline = time.monotonic() + _MSI_TIMEOUT
    with subprocess.Popen(cmd, cwd=output.parent, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW) as child:
        try:
            while child.poll() is None:
                if cancel.wait(0.1):
                    _check_cancel(cancel)
                if time.monotonic() >= deadline:
                    raise VoiceAssetError("eSpeak NG extraction timed out.")
            _check_cancel(cancel)
            if child.returncode:
                raise VoiceAssetError(f"Windows Installer could not extract eSpeak NG (exit {child.returncode}).")
        finally:
            if child.poll() is None:
                child.kill()


def _espeak_missing(root: Path, cancel: Event) -> bool:
    _check_directory_chain(root.parent, missing_ok=True)
    try:
        ordinary = _plain_dir(root)
    except FileNotFoundError:
        return True
    if not ordinary or not _matches_espeak(root, cancel):
        raise VoiceAssetError(f"Refusing to replace an unverified eSpeak NG destination: {root}. Move it aside and retry.")
    return False


def install_pack(store_dir: str | os.PathLike[str], progress: Callable[[str, float], None], cancel: Event,
                 *, local_dir: Path | None = None) -> None:
    """Keep verified components and interrupted downloads; local_dir never uses the network."""
    _check_cancel(cancel)
    store = Path(store_dir).absolute()
    root = phonemizer_root(store)
    parent = root.parent
    try:
        _check_directory_chain(store, missing_ok=True)
        model_missing = not ready(store)
        espeak_missing = _espeak_missing(root, cancel)
        _, free = _requirements(store, model_missing, espeak_missing, online=local_dir is None)
        if free:
            store.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(store).free < free:
                raise VoiceAssetError(f"The voice pack needs {free:,} free bytes to download and install.")
        split = 0.85 if model_missing and espeak_missing else 0.99 if model_missing else 0.0
        if model_missing:
            def model_progress(label, fraction):
                if fraction < 1.0:
                    progress(label, split * fraction)

            model_file = local_dir / f"{MODEL_NAME}.tar.bz2" if local_dir is not None else None
            install(store, model_progress, cancel, local_file=model_file)
        if espeak_missing:
            _check_cancel(cancel)
            parent.mkdir(exist_ok=True)
            _check_directory_chain(parent)
            with _store_lock(parent):
                if _espeak_missing(root, cancel):
                    def espeak_progress(label, fraction):
                        progress(label, split + (1.0 - split) * fraction)

                    cached = _espeak_download(parent) if local_dir is None else None
                    free = ESPEAK_MIN_FREE_BYTES - _cached_bytes(cached, ESPEAK_MSI_BYTES)
                    if shutil.disk_usage(parent).free < free:
                        raise VoiceAssetError(f"eSpeak NG needs {free:,} free bytes to download and install.")
                    if cached is not None:
                        _download(cached, espeak_progress, cancel, open_asset=_open_espeak,
                                  name="eSpeak NG", size=ESPEAK_MSI_BYTES, sha256=ESPEAK_MSI_SHA256)
                    with tempfile.TemporaryDirectory(prefix=".install-", dir=parent) as staging:
                        workspace = Path(staging)
                        archive = cached if cached is not None else workspace / "espeak-ng.msi"
                        output = workspace / "expanded"
                        if local_dir is not None:
                            _stage_local_asset(archive, espeak_progress, cancel, name="eSpeak NG",
                                               size=ESPEAK_MSI_BYTES, sha256=ESPEAK_MSI_SHA256,
                                               local_file=local_dir / "espeak-ng.msi")
                        espeak_progress("Extracting verified eSpeak NG", 0.70)
                        _check_cancel(cancel)
                        _extract_msi(archive, output, cancel)
                        candidate = output / "eSpeak NG"
                        _check_directory_chain(candidate)
                        if not _matches_espeak(candidate, cancel):
                            raise VoiceAssetError("Extracted eSpeak NG does not match the pinned payload.")
                        espeak_progress("Activating eSpeak NG", 0.99)
                        _check_cancel(cancel)
                        _check_directory_chain(parent)
                        candidate.rename(root)
                        _remove_download(cached)
    except OSError as exc:
        raise VoiceAssetError(f"Could not install the optional voice pack: {exc}") from exc
    progress("Voice pack ready", 1.0)
