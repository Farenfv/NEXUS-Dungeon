"""Offline asset installer checks (run with pytest --noconftest from backend)."""

import hashlib
import http.client
import io
import os
import socket
import subprocess
import sys
import tarfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from urllib.request import Request

import pytest


@pytest.fixture
def assets():
    from app import voice_assets

    return voice_assets


_FILES = {
    "model.onnx": b"model",
    "voices.bin": b"voices",
    "tokens.txt": b"tokens",
    "espeak-ng-data/en_dict": b"dictionary",
    "LICENSE": b"license",
}


def _archive(assets, files=_FILES):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:bz2") as tar:
        for name, payload in files.items():
            member = tarfile.TarInfo(f"{assets.MODEL_NAME}/{name}")
            member.size = len(payload)
            tar.addfile(member, io.BytesIO(payload))
    return data.getvalue()


def _pin(assets, monkeypatch, archive):
    monkeypatch.setattr(assets, "ARCHIVE_BYTES", len(archive))
    monkeypatch.setattr(assets, "ARCHIVE_SHA256", hashlib.sha256(archive).hexdigest())
    monkeypatch.setattr(assets, "MODEL_BYTES", sum(map(len, _FILES.values())))
    inventory = sorted([("espeak-ng-data", -1), *((p, len(b)) for p, b in _FILES.items())])
    digest = hashlib.sha256("".join(f"{size} {name}\n" for name, size in inventory).encode()).hexdigest()
    monkeypatch.setattr(assets, "_INVENTORY_SHA256", digest)


def _response(assets, monkeypatch, body):
    class Response(io.BytesIO):
        headers = http.client.HTTPMessage()
        status = 200

    monkeypatch.setattr(assets, "_open_archive", lambda: Response(body))


def test_install_publishes_verified_tree_and_reuses_it_offline(tmp_path, monkeypatch, assets):
    store = tmp_path / "custom-store"
    root = assets.model_root(store)
    assert root == store / "voice-models" / "kokoro-multi-lang-v1_0"
    assert not assets.ready(store)
    assert not store.exists()
    archive = _archive(assets)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    events = []

    def progress(label, fraction):
        events.append((label, fraction))
        assert assets.ready(store) == (fraction == 1.0)

    assert assets.install(store, progress, Event()) == root
    assert {p: (root / p).read_bytes() for p in _FILES} == _FILES
    assert assets.ready(store)
    assert events[-1][1] == 1.0
    assert all(label for label, _ in events)
    assert [f for _, f in events] == sorted(f for _, f in events)
    assert not list(root.parent.glob(".install-*"))
    monkeypatch.setattr(assets, "_open_archive", lambda: pytest.fail("unexpected retry download"))
    assert assets.install(store, progress, Event()) == root
    assert assets.ready(store)


def test_standalone_import_and_readiness_do_not_load_app_or_touch_store(tmp_path):
    module = Path(__file__).resolve().parents[1] / "app" / "voice_assets.py"
    script = """
import importlib.util, sys
from pathlib import Path

class DenyApp:
    def find_spec(self, fullname, *args):
        if fullname == 'app' or fullname.startswith(('app.', 'sherpa_onnx')):
            raise AssertionError(fullname)

sys.meta_path.insert(0, DenyApp())
spec = importlib.util.spec_from_file_location('launcher_voice_assets', sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
store = Path(sys.argv[2])
assert not module.ready(store)
assert not module.pack_ready(store)
assert module.pack_requirements(store)[0] == module.ARCHIVE_BYTES + module.ESPEAK_MSI_BYTES
assert not store.exists()
"""
    subprocess.run([sys.executable, "-IBS", "-c", script, str(module), str(tmp_path / "absent")],
                   check=True, timeout=10)


@pytest.mark.parametrize("change, message", [
    (lambda b: b[:-1], "byte count"),
    (lambda b: b + b"x", "byte count"),
    (lambda b: bytes([b[0] ^ 1]) + b[1:], "SHA-256"),
])
def test_pin_verified_before_unpacking(tmp_path, monkeypatch, assets, change, message):
    archive = _archive(assets)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, change(archive))
    monkeypatch.setattr(assets, "_unpack", lambda *args: pytest.fail("unverified archive reached unpacker"))
    with pytest.raises(assets.VoiceAssetError, match=message):
        assets.install(tmp_path, lambda *_: None, Event())
    assert not assets.model_root(tmp_path).exists()
    assert not list(assets.model_root(tmp_path).parent.glob(".install-*"))


def _member_archive(name, type=tarfile.REGTYPE, size=0):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:bz2") as tar:
        member = tarfile.TarInfo(name)
        member.type = type
        member.size = size
        tar.addfile(member, io.BytesIO(b"x" * size))
    return raw.getvalue()


@pytest.mark.parametrize("path, kind, message", [
    ("../outside", tarfile.REGTYPE, "unsafe member path"),
    ("/absolute", tarfile.REGTYPE, "unsafe member path"),
    ("{root}/../outside", tarfile.REGTYPE, "unsafe member path"),
    ("{root}/foo\\bar", tarfile.REGTYPE, "unsafe member path"),
    ("{root}/drive:stream", tarfile.REGTYPE, "unsafe member path"),
    ("{root}/aux.txt", tarfile.REGTYPE, "unsafe member path"),
    ("{root}/name.", tarfile.REGTYPE, "unsafe member path"),
    ("{root}/link", tarfile.SYMTYPE, "unsupported member type"),
    ("{root}/link", tarfile.LNKTYPE, "unsupported member type"),
    ("{root}/pipe", tarfile.FIFOTYPE, "unsupported member type"),
    ("{root}/metadata", tarfile.XHDTYPE, "unsupported member type"),
])
def test_rejects_unsupported_archive_entries(tmp_path, monkeypatch, assets, path, kind, message):
    archive = _member_archive(path.format(root=assets.MODEL_NAME), kind)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    with pytest.raises(assets.VoiceAssetError, match=message):
        assets.install(tmp_path, lambda *_: None, Event())
    assert not assets.model_root(tmp_path).exists()
    assert not list(assets.model_root(tmp_path).parent.glob(".install-*"))


def test_expanded_size_bound(tmp_path, monkeypatch, assets):
    archive = _member_archive(f"{assets.MODEL_NAME}/file", size=1024)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    with pytest.raises(assets.VoiceAssetError, match="exceeds its bounds"):
        assets.install(tmp_path, lambda *_: None, Event())
    assert not assets.ready(tmp_path)


def test_case_insensitive_duplicate_rejected(tmp_path, monkeypatch, assets):
    archive = _archive(assets, {"Tokens.txt": b"", "tokens.txt": b""})
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    with pytest.raises(assets.VoiceAssetError, match="duplicate"):
        assets.install(tmp_path, lambda *_: None, Event())
    assert not assets.ready(tmp_path)


def test_entry_count_bound(tmp_path, monkeypatch, assets):
    archive = _archive(assets, {str(i): b"" for i in range(4)})
    _pin(assets, monkeypatch, archive)
    monkeypatch.setattr(assets, "_MAX_ENTRIES", 3)
    _response(assets, monkeypatch, archive)
    with pytest.raises(assets.VoiceAssetError, match="too many entries"):
        assets.install(tmp_path, lambda *_: None, Event())
    assert not assets.ready(tmp_path)


@pytest.mark.parametrize("phase", ["Downloading", "Unpacking", "Activating"])
def test_cancel_preserves_existing_tree_before_activation(tmp_path, monkeypatch, assets, phase):
    archive = _archive(assets)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    root = assets.model_root(tmp_path)
    root.mkdir(parents=True)
    (root / "previous").write_bytes(b"old")
    cancel = Event()

    def progress(label, fraction):
        if fraction > 0 and label.startswith(phase):
            cancel.set()

    with pytest.raises(assets.InstallCancelled):
        assets.install(tmp_path, progress, cancel)
    assert (root / "previous").read_bytes() == b"old"
    assert not assets.ready(tmp_path)
    assert not list(root.parent.glob(".install-*"))
    assert assets.install(tmp_path, lambda *_: None, Event()) == root
    assert assets.ready(tmp_path)


def test_already_cancelled_does_not_create_store(tmp_path, assets):
    cancel = Event()
    cancel.set()
    store = tmp_path / "absent"
    with pytest.raises(assets.InstallCancelled):
        assets.install(store, lambda *_: pytest.fail("unexpected progress"), cancel)
    assert not store.exists()


def test_disk_preflight_does_not_open_network(tmp_path, monkeypatch, assets):
    monkeypatch.setattr(assets.shutil, "disk_usage", lambda _: SimpleNamespace(free=assets.MIN_FREE_BYTES - 1))
    monkeypatch.setattr(assets, "_open_archive", lambda: pytest.fail("unexpected download"))
    with pytest.raises(assets.VoiceAssetError, match="free bytes"):
        assets.install(tmp_path, lambda *_: None, Event())
    assert not assets.ready(tmp_path)


def test_incomplete_install_can_be_repaired(tmp_path, monkeypatch, assets):
    archive = _archive(assets)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    root = assets.install(tmp_path, lambda *_: None, Event())
    (root / "espeak-ng-data" / "en_dict").unlink()
    assert not assets.ready(tmp_path)
    assert assets.install(tmp_path, lambda *_: None, Event()) == root
    assert assets.ready(tmp_path)


def test_same_store_reentrant_install_does_not_download_twice(tmp_path, monkeypatch, assets):
    archive = _archive(assets)
    _pin(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)

    def progress(label, fraction):
        if fraction == 0:
            with pytest.raises(assets.VoiceAssetError, match="another install"):
                assets.install(tmp_path, lambda *_: pytest.fail("second install is running"), Event())

    assets.install(tmp_path, progress, Event())
    assert assets.ready(tmp_path)


def test_http_read_failure_is_retryable_and_leaves_no_staging(tmp_path, monkeypatch, assets):
    class Interrupted(io.BytesIO):
        headers = http.client.HTTPMessage()
        status = 200

        def read1(self, size=-1, /):
            raise http.client.IncompleteRead(b"partial response")

    monkeypatch.setattr(assets, "_open_archive", Interrupted)
    with pytest.raises(assets.VoiceAssetError, match="interrupted"):
        assets.install(tmp_path, lambda *_: None, Event())
    root = assets.model_root(tmp_path)
    assert not root.exists()
    assert not list(root.parent.glob(".install-*"))


@pytest.mark.parametrize("url", ["http://release-assets.githubusercontent.com/model", "https://example.com/model"])
def test_download_rejects_non_release_cdn_redirect(assets, url):
    original = Request(assets.ARCHIVE_URL)
    with pytest.raises(assets.VoiceAssetError, match="unexpected model download redirect"):
        assets._ReleaseRedirect().redirect_request(original, io.BytesIO(), 302, "Found", {}, url)


def test_release_cdn_redirect_preserves_range_and_identity_encoding(assets):
    original = Request(assets.ARCHIVE_URL, headers={"Range": "bytes=17-", "Accept-Encoding": "identity"})
    response = assets._ReleaseRedirect().redirect_request(
        original, io.BytesIO(), 302, "Found", {}, "https://release-assets.githubusercontent.com/model")
    assert response.get_header("Range") == "bytes=17-"
    assert response.get_header("Accept-encoding") == "identity"


_ESPEAK_FILES = {
    "espeak-ng.exe": b"exe",
    "libespeak-ng.dll": b"dll",
    "espeak-ng-data/en_dict": b"en",
    "espeak-ng-data/phontab": b"tab",
}
_MSI = b"pinned msi"


@pytest.fixture
def pack(assets, monkeypatch):
    archive = _archive(assets)
    _pin_pack(assets, monkeypatch, archive)
    _response(assets, monkeypatch, archive)
    monkeypatch.setattr(assets, "_open_espeak", lambda: _msi_response(_MSI))
    return assets


def _pin_pack(assets, monkeypatch, archive):
    _pin(assets, monkeypatch, archive)
    monkeypatch.setattr(assets, "ESPEAK_MSI_BYTES", len(_MSI))
    monkeypatch.setattr(assets, "ESPEAK_MSI_SHA256", hashlib.sha256(_MSI).hexdigest())
    monkeypatch.setattr(assets, "_ESPEAK_BYTES", sum(map(len, _ESPEAK_FILES.values())))
    rows = {"espeak-ng-data": "-1 espeak-ng-data\n"}
    rows.update({name: f"{len(body)} {name}\n{hashlib.sha256(body).hexdigest()}\n"
                 for name, body in _ESPEAK_FILES.items()})
    digest = hashlib.sha256("".join(rows[key] for key in sorted(rows)).encode()).hexdigest()
    monkeypatch.setattr(assets, "_ESPEAK_TREE_SHA256", digest)

    def extract(archive, output, cancel):
        assert archive.suffix == ".msi"
        assert archive.read_bytes() == _MSI
        root = output / "eSpeak NG"
        for name, body in _ESPEAK_FILES.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
        (output / "espeak-ng.msi").write_bytes(b"administrative MSI; don't publish")

    monkeypatch.setattr(assets, "_extract_msi", extract)


def _msi_response(body):
    class Response(io.BytesIO):
        headers = http.client.HTTPMessage()
        status = 200
    return Response(body)


@pytest.mark.parametrize("upgrade", [False, True])
def test_pack_installs_both_components_and_preserves_existing_model(tmp_path, monkeypatch, pack, upgrade):
    model = pack.model_root(tmp_path)
    espeak = tmp_path / "voice" / "espeak-ng"
    mtime = None
    if upgrade:
        pack.install(tmp_path, lambda *_: None, Event())
        mtime = model.stat().st_mtime_ns
        monkeypatch.setattr(pack, "_open_archive", lambda: pytest.fail("redownloaded existing model"))
        assert pack.ready(tmp_path)
    assert not pack.pack_ready(tmp_path)
    assert pack.pack_requirements(tmp_path) == (
        pack.ESPEAK_MSI_BYTES + (0 if upgrade else pack.ARCHIVE_BYTES),
        pack.ESPEAK_MIN_FREE_BYTES if upgrade else pack.MIN_FREE_BYTES,
    )
    progress = []

    def report(label, fraction):
        assert pack.pack_ready(tmp_path) == (fraction == 1)
        progress.append(fraction)

    pack.install_pack(tmp_path, report, Event())
    assert progress == sorted(progress) and progress[-1] == 1
    assert pack.pack_requirements(tmp_path) == (0, 0)
    if mtime is not None:
        assert model.stat().st_mtime_ns == mtime
    assert {name: (espeak / name).read_bytes() for name in _ESPEAK_FILES} == _ESPEAK_FILES
    assert not list(espeak.parent.glob(".install-*"))
    assert not list(tmp_path.rglob("*.msi"))
    monkeypatch.setattr(pack, "_open_espeak", lambda: pytest.fail("redownloaded pinned eSpeak"))
    pack.install_pack(tmp_path, lambda *_: None, Event())
    (espeak / "libespeak-ng.dll").write_bytes(b"bad")
    assert pack.ready(tmp_path) and not pack.pack_ready(tmp_path)
    with pytest.raises(pack.VoiceAssetError, match="unverified"):
        pack.install_pack(tmp_path, lambda *_: None, Event())
    assert (espeak / "libespeak-ng.dll").read_bytes() == b"bad"


def test_local_pack_installs_without_network_and_preserves_sources(tmp_path, monkeypatch, pack):
    files = tmp_path / "offline files"
    files.mkdir()
    with pack._open_archive() as response:
        model = response.read()
    model_file = files / f"{pack.MODEL_NAME}.tar.bz2"
    msi_file = files / "espeak-ng.msi"
    model_file.write_bytes(model)
    msi_file.write_bytes(_MSI)
    monkeypatch.setattr(pack, "_open_archive", lambda: pytest.fail("offline pack contacted model host"))
    monkeypatch.setattr(pack, "_open_espeak", lambda: pytest.fail("offline pack contacted phonemizer host"))
    store = tmp_path / "voice data"
    pack.install_pack(store, lambda *_: None, Event(), local_dir=files)
    assert pack.pack_ready(store)
    assert model_file.read_bytes() == model
    assert msi_file.read_bytes() == _MSI


def test_local_pack_reuses_ready_voice_model_and_does_not_download_missing_msi(tmp_path, monkeypatch, pack):
    store = tmp_path / "voice data"
    root = pack.install(store, lambda *_: None, Event())
    before = root.stat().st_mtime_ns
    files = tmp_path / "offline files"
    files.mkdir()
    monkeypatch.setattr(pack, "_open_archive", lambda: pytest.fail("reopened installed model"))
    monkeypatch.setattr(pack, "_open_espeak", lambda: pytest.fail("local setup fell back to network"))
    with pytest.raises(pack.VoiceAssetError, match="missing espeak-ng.msi"):
        pack.install_pack(store, lambda *_: None, Event(), local_dir=files)
    assert root.stat().st_mtime_ns == before
    assert pack.ready(store) and not pack.pack_ready(store)
    (files / "espeak-ng.msi").write_bytes(_MSI)
    pack.install_pack(store, lambda *_: None, Event(), local_dir=files)
    assert root.stat().st_mtime_ns == before
    assert pack.pack_ready(store)


@pytest.mark.parametrize("body, message", [(_MSI[:-1], "byte count"), (_MSI + b"!", "byte count"),
                                             (b"X" + _MSI[1:], "SHA-256")])
def test_msi_is_pinned_before_extraction(tmp_path, monkeypatch, pack, body, message):
    pack.install(tmp_path, lambda *_: None, Event())
    monkeypatch.setattr(pack, "_open_espeak", lambda: _msi_response(body))
    monkeypatch.setattr(pack, "_extract_msi", lambda *_: pytest.fail("unverified MSI reached extractor"))
    with pytest.raises(pack.VoiceAssetError, match=message):
        pack.install_pack(tmp_path, lambda *_: None, Event())
    assert pack.ready(tmp_path) and not pack.pack_ready(tmp_path)
    assert not list(tmp_path.rglob(".install-*"))


def test_cancel_before_espeak_activation_leaves_existing_model(tmp_path, monkeypatch, pack):
    pack.install(tmp_path, lambda *_: None, Event())
    cancel = Event()

    def report(label, _fraction):
        if label == "Activating eSpeak NG":
            cancel.set()

    with pytest.raises(pack.InstallCancelled):
        pack.install_pack(tmp_path, report, cancel)
    assert pack.ready(tmp_path) and not pack.pack_ready(tmp_path)
    assert not (tmp_path / "voice" / "espeak-ng").exists()
    assert not list(tmp_path.rglob(".install-*"))
    monkeypatch.setattr(pack, "_open_archive", lambda **_: pytest.fail("redownloaded installed model"))
    monkeypatch.setattr(pack, "_open_espeak", lambda **_: pytest.fail("redownloaded verified complete archive"))
    assert pack.pack_requirements(tmp_path)[0] == 0
    pack.install_pack(tmp_path, lambda *_: None, Event())
    assert pack.pack_ready(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="NTFS junctions")
@pytest.mark.parametrize("part", ["store", "voice", "espeak-ng"])
def test_junctions_are_rejected_without_touching_the_target(tmp_path, monkeypatch, assets, part):
    store = tmp_path / "store"
    junction = {"store": store, "voice": store / "voice", "espeak-ng": assets.phonemizer_root(store)}[part]
    junction.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_bytes(b"keep")
    subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(outside)],
                   check=True, capture_output=True, timeout=5)
    monkeypatch.setattr(assets, "_open_archive", lambda: pytest.fail("downloaded through a junction"))
    monkeypatch.setattr(assets, "_open_espeak", lambda: pytest.fail("downloaded through a junction"))
    assert not assets.pack_ready(store)
    with pytest.raises(assets.VoiceAssetError, match="ordinary directories|unverified"):
        assets.install_pack(store, lambda *_: None, Event())
    assert list(outside.iterdir()) == [sentinel] and sentinel.read_bytes() == b"keep"


def test_pack_disk_preflight_counts_only_missing_assets(tmp_path, monkeypatch, pack):
    pack.install(tmp_path, lambda *_: None, Event())
    monkeypatch.setattr(pack.shutil, "disk_usage", lambda _: SimpleNamespace(free=pack.ESPEAK_MIN_FREE_BYTES - 1))
    monkeypatch.setattr(pack, "_open_espeak", lambda: pytest.fail("downloaded without disk headroom"))
    with pytest.raises(pack.VoiceAssetError, match=f"{pack.ESPEAK_MIN_FREE_BYTES:,} free bytes"):
        pack.install_pack(tmp_path, lambda *_: None, Event())
    assert pack.ready(tmp_path) and not pack.pack_ready(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="Windows Installer")
@pytest.mark.parametrize("cause", ["cancelled", "timed out"])
def test_msi_extraction_stops_owned_child(tmp_path, monkeypatch, assets, cause):
    from unittest.mock import MagicMock

    child = MagicMock()
    child.__enter__.return_value = child
    child.poll.return_value = None
    cancel = Event()
    archive, expanded = tmp_path / "espeak-ng.msi", tmp_path / "staging" / "expanded"

    def spawn(cmd, **kwargs):
        assert Path(cmd[0]).is_absolute() and Path(cmd[0]).name == "msiexec.exe"
        assert cmd[1:] == ["/a", str(archive), "/qn", "/norestart", f"TARGETDIR={expanded}"]
        assert kwargs["cwd"] == expanded.parent
        if cause == "cancelled":
            cancel.set()
        return child

    monkeypatch.setattr(assets.subprocess, "Popen", spawn)
    monkeypatch.setattr(assets, "_MSI_TIMEOUT", 0)
    kind = assets.InstallCancelled if cause == "cancelled" else assets.VoiceAssetError
    with pytest.raises(kind, match=cause):
        assets._extract_msi(archive, expanded, cancel)
    child.kill.assert_called_once()


@contextmanager
def _loopback(assets):
    payloads = {"/model": _archive(assets), "/msi": _MSI}
    requests = []
    options = {}

    class Release(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            range_header = self.headers.get("Range")
            requests.append((self.path, range_header))
            body = payloads[self.path]
            size = len(body)
            if range_header and not options.get("ignore_range"):
                offset = int(range_header.removeprefix("bytes=").removesuffix("-"))
                self.send_response(206)
                total = size + 1 if options.get("range_total") else size
                self.send_header("Content-Range", f"bytes {offset}-{size - 1}/{total}")
                if options.get("duplicate_range"):
                    self.send_header("Content-Range", f"bytes 0-{size - 1}/{size}")
                body = body[offset:]
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.path == options.get("cut"):
                body = body[:size // 2]
            self.wfile.write(body)

    with HTTPServer(("127.0.0.1", 0), Release) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", payloads, requests, options
        finally:
            server.shutdown()
            thread.join(timeout=3)


def _install_worker(store, url, outcome, *, returncode=0):
    worker = subprocess.run([sys.executable, "-IB", str(Path(__file__).resolve()),
                             str(store), url, outcome], capture_output=True, text=True, timeout=10)
    assert worker.returncode == returncode, worker.stdout + worker.stderr
    return worker.stdout


@pytest.mark.parametrize("component, outcome, returncode", [
    ("/model", "interrupted", 0), ("/msi", "interrupted", 0),
    ("/model", "cancelled", 0), ("/model", "abrupt", 23),
])
def test_pack_resumes_native_http_across_processes(tmp_path, monkeypatch, assets, component, outcome, returncode):
    with _loopback(assets) as (url, payloads, requests, options):
        _pin_pack(assets, monkeypatch, payloads["/model"])
        options["cut"] = component
        initial_bytes, initial_disk = assets.pack_requirements(tmp_path)
        _install_worker(tmp_path, url, outcome, returncode=returncode)
        first_requests = [("/model", None)]
        offset = len(payloads[component]) // 2
        [partial] = list(tmp_path.rglob(".download-*"))
        saved = partial.read_bytes()
        if outcome != "interrupted":
            assert 0 < len(saved) <= offset
            offset = len(saved)
        assert saved == payloads[component][:offset]
        if component == "/msi":
            first_requests.append(("/msi", None))
            initial_bytes, initial_disk = assets.ESPEAK_MSI_BYTES, assets.ESPEAK_MIN_FREE_BYTES
        assert requests == first_requests
        assert assets.ready(tmp_path) == (component == "/msi")
        assert not assets.pack_ready(tmp_path)
        assert assets.pack_requirements(tmp_path) == (initial_bytes - offset, initial_disk - offset)
        assert not list(tmp_path.rglob(".install-*"))

        options.clear()
        output = _install_worker(tmp_path, url, "ready")
        assert f"{offset:,} / {len(payloads[component]):,} bytes" in output
        assert requests == first_requests + [(component, f"bytes={offset}-")] + (
            [("/msi", None)] if component == "/model" else [])
        assert assets.pack_ready(tmp_path)
        assert {p: (assets.model_root(tmp_path) / p).read_bytes() for p in _FILES} == _FILES
        assert {p: (assets.phonemizer_root(tmp_path) / p).read_bytes() for p in _ESPEAK_FILES} == _ESPEAK_FILES
        _install_worker(tmp_path, url, "ready")
        assert len(requests) == 3
        assert not list(tmp_path.rglob(".download-*"))


def test_range_ignored_restarts_at_zero_without_appending(tmp_path, assets):
    with _loopback(assets) as (url, payloads, requests, options):
        options["cut"] = "/model"
        _install_worker(tmp_path, url, "interrupted")
        options.clear()
        options["ignore_range"] = True
        output = _install_worker(tmp_path, url, "ready")
        assert f"Restarting Kokoro voice model (0 / {len(payloads['/model']):,} bytes)" in output
        assert requests == [("/model", None), ("/model", f"bytes={len(payloads['/model']) // 2}-"), ("/msi", None)]


@pytest.mark.parametrize("bad_range", ["range_total", "duplicate_range"])
def test_rejects_inexact_native_content_range_before_activation(tmp_path, assets, bad_range):
    with _loopback(assets) as (url, payloads, requests, options):
        options["cut"] = "/model"
        _install_worker(tmp_path, url, "interrupted")
        options.clear()
        options[bad_range] = True
        _install_worker(tmp_path, url, "range")
        assert not assets.model_root(tmp_path).exists()
        assert not list(tmp_path.rglob(".download-*"))
        options.clear()
        _install_worker(tmp_path, url, "ready")
        assert requests == [("/model", None), ("/model", f"bytes={len(payloads['/model']) // 2}-"),
                            ("/model", None), ("/msi", None)]


def test_resume_rehashes_corrupt_prefix_and_discards_failed_full_pin(tmp_path, assets):
    with _loopback(assets) as (url, payloads, requests, options):
        options["cut"] = "/model"
        _install_worker(tmp_path, url, "interrupted")
        [partial] = list(tmp_path.rglob(".download-*"))
        body = partial.read_bytes()
        partial.write_bytes(bytes([body[0] ^ 1]) + body[1:])
        options.clear()
        _install_worker(tmp_path, url, "hash")
        assert not assets.model_root(tmp_path).exists()
        assert not partial.exists()
        _install_worker(tmp_path, url, "ready")
        assert requests == [("/model", None), ("/model", f"bytes={len(payloads['/model']) // 2}-"),
                            ("/model", None), ("/msi", None)]


def test_manual_install_neither_uses_nor_discards_an_online_prefix(tmp_path, monkeypatch, pack):
    store, files = tmp_path / "store", tmp_path / "files"
    files.mkdir()
    archive = _archive(pack)
    _response(pack, monkeypatch, archive[:8])
    with pytest.raises(pack.VoiceAssetError, match="byte count"):
        pack.install_pack(store, lambda *_: None, Event())
    [partial] = list(store.rglob(".download-*"))
    (files / f"{pack.MODEL_NAME}.tar.bz2").write_bytes(archive)
    monkeypatch.setattr(pack, "_open_archive", lambda **_: pytest.fail("manual install used network"))
    monkeypatch.setattr(pack, "_open_espeak", lambda **_: pytest.fail("manual install used network"))
    with pytest.raises(pack.VoiceAssetError, match="missing espeak-ng.msi"):
        pack.install_pack(store, lambda *_: None, Event(), local_dir=files)
    assert partial.read_bytes() == archive[:8]
    assert pack.ready(store) and not pack.pack_ready(store)
    (files / "espeak-ng.msi").write_bytes(_MSI)
    pack.install_pack(store, lambda *_: None, Event(), local_dir=files)
    assert pack.pack_ready(store) and partial.read_bytes() == archive[:8]


def test_foreign_pin_is_not_counted_or_resumed(tmp_path, monkeypatch, pack):
    archive = _archive(pack)
    _response(pack, monkeypatch, archive[:8])
    with monkeypatch.context() as older:
        older.setattr(pack, "ARCHIVE_SHA256", "f" * 64)
        with pytest.raises(pack.VoiceAssetError, match="byte count"):
            pack.install_pack(tmp_path, lambda *_: None, Event())
    [partial] = list(tmp_path.rglob(".download-*"))
    assert pack.pack_requirements(tmp_path)[0] == len(archive) + len(_MSI)
    _response(pack, monkeypatch, archive)  # accepts only a no-offset call
    pack.install_pack(tmp_path, lambda *_: None, Event())
    assert pack.pack_ready(tmp_path) and partial.read_bytes() == archive[:8]


def test_persistent_download_refuses_hardlink_without_touching_payload(tmp_path, monkeypatch, pack):
    path = pack._model_download(pack.model_root(tmp_path).parent)
    path.parent.mkdir()
    sentinel = tmp_path / "sentinel"
    sentinel.write_bytes(b"keep")
    os.link(sentinel, path)
    monkeypatch.setattr(pack, "_open_archive", lambda **_: pytest.fail("unsafe cache reached transport"))
    assert pack.pack_requirements(tmp_path)[0] == pack.ARCHIVE_BYTES + pack.ESPEAK_MSI_BYTES
    with pytest.raises(pack.VoiceAssetError, match="ordinary files"):
        pack.install_pack(tmp_path, lambda *_: None, Event())
    assert path.read_bytes() == sentinel.read_bytes() == b"keep"


if __name__ == "__main__":
    # Native HTTP client and model unpacker; only the pins/URLs and the MSI
    # administrative extraction are fixture inputs in these fresh processes.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from app import voice_assets

    store, url, outcome = sys.argv[1:]
    port = int(url.rsplit(":", 1)[1])
    connect = socket.create_connection

    def loopback_only(address, *args, **kwargs):
        assert address == ("127.0.0.1", port), address
        return connect(address, *args, **kwargs)

    socket.create_connection = loopback_only
    with pytest.MonkeyPatch.context() as pins:
        _pin_pack(voice_assets, pins, _archive(voice_assets))
        pins.setattr(voice_assets, "ARCHIVE_URL", url + "/model")
        pins.setattr(voice_assets, "ESPEAK_MSI_URL", url + "/msi")
        pins.setattr(voice_assets, "_IO_TIMEOUT", 2)
        pins.setattr(voice_assets, "_DOWNLOAD_TIMEOUT", 5)
        cancel = Event()

        def report(label, fraction):
            print(label, fraction, flush=True)
            if label.startswith("Downloading Kokoro") and fraction > 0:
                if outcome == "cancelled":
                    cancel.set()
                if outcome == "abrupt":
                    os._exit(23)  # Simulate launcher termination without Python cleanup.

        try:
            voice_assets.install_pack(store, report, cancel)
        except voice_assets.InstallCancelled:
            assert outcome == "cancelled"
        except voice_assets.VoiceAssetError as exc:
            expected = {"interrupted": "byte count", "range": "Content-Range", "hash": "SHA-256"}.get(outcome)
            assert expected and expected in str(exc), str(exc)
        else:
            assert outcome == "ready" and voice_assets.pack_ready(store), outcome
