"""Windows-only process ownership and passive resource probes for long_context_ab."""
import ctypes as c
from ctypes import wintypes as w
import os
from pathlib import Path
import socket
import struct
import subprocess
from contextlib import contextmanager

GIB = 1 << 30


class Memory(c.Structure):
    _fields_ = [("length", w.DWORD), ("load", w.DWORD)] + [
        (field, c.c_uint64) for field in ("total", "available", "commit_total", "commit_available",
                                        "virtual_total", "virtual_available", "extended_available")
    ]


def ram():
    value = Memory()
    value.length = c.sizeof(value)
    if not c.windll.kernel32.GlobalMemoryStatusEx(c.byref(value)):
        raise OSError("GlobalMemoryStatusEx failed")
    return {"ram_total_bytes": value.total, "ram_available_bytes": value.available,
            "commit_available_bytes": value.commit_available}


def resources():
    path = Path(os.environ["SystemRoot"]) / "System32/nvidia-smi.exe"
    output = subprocess.run([str(path), "--query-gpu=uuid,memory.total,memory.used,memory.free",
                             "--format=csv,noheader,nounits"], check=True, capture_output=True,
                            text=True, timeout=2, creationflags=subprocess.CREATE_NO_WINDOW).stdout
    rows = [line.strip().split(",") for line in output.splitlines() if line.strip()]
    if len(rows) != 1 or len(rows[0]) != 4 or not rows[0][0].startswith("GPU-"):
        raise RuntimeError("expected exactly one NVIDIA adapter with dedicated-memory telemetry")
    gpu, total, used, free = rows[0]
    return dict(ram(), gpu_uuid=gpu, vram_total_mib=int(total), vram_used_mib=int(used), vram_free_mib=int(free))


def listener_pid(port):
    """IPv4 OS listener table, independent of TCP client or HTTP response."""
    table = c.windll.iphlpapi.GetExtendedTcpTable
    size = w.DWORD()
    # TCP_TABLE_OWNER_PID_LISTENER=3; an address/port row is 6 DWORDs.
    if table(None, c.byref(size), False, socket.AF_INET, 3, 0) != 122:
        raise OSError("cannot size Windows TCP owner table")
    for _ in range(3):
        buf = c.create_string_buffer(size.value)
        result = table(buf, c.byref(size), False, socket.AF_INET, 3, 0)
        if result == 122:
            continue
        if result != 0:
            raise OSError(f"cannot read Windows TCP owner table ({result})")
        # Windows can report trailing slack bytes in the size out-parameter.
        count, = struct.unpack_from("<I", buf)
        end = 4 + count * 24
        if end > len(buf):
            raise OSError("truncated Windows TCP owner table")
        owners = [pid for _, ip, local, _, _, pid in struct.iter_unpack("<6I", buf.raw[4:end])
                  if ip in (0, 0x0100007f) and socket.ntohs(local & 0xffff) == port]
        if len(owners) > 1:
            raise RuntimeError("ambiguous Windows loopback listener ownership")
        return owners[0] if owners else None
    raise OSError("Windows TCP owner table kept changing")


class BasicLimits(c.Structure):
    _fields_ = [("process_time", c.c_int64), ("job_time", c.c_int64), ("flags", w.DWORD),
                ("min_ws", c.c_size_t), ("max_ws", c.c_size_t), ("active", w.DWORD),
                ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD)]


class ExtendedLimits(c.Structure):
    _fields_ = [("basic", BasicLimits), ("io", c.c_uint64 * 6), ("process_memory", c.c_size_t),
                ("job_memory", c.c_size_t), ("peak_process", c.c_size_t), ("peak_job", c.c_size_t)]


class OwnedProcess:
    def __init__(self, worker, job, kernel):
        self.worker = worker
        self.job = job
        self.kernel = kernel

    def abort(self):
        if not self.kernel.TerminateJobObject(self.job, 1):
            raise c.WinError(c.get_last_error())


@contextmanager
def owned_server(exe, out, env):
    """Enroll the suspended process before it can create a runner or bind a port."""
    kernel = c.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
    kernel.CreateJobObjectW.restype = w.HANDLE
    kernel.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    kernel.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    resume = c.WinDLL("ntdll").NtResumeProcess
    resume.argtypes = [w.HANDLE]
    resume.restype = w.LONG
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    worker = None
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; no breakaway
        if not kernel.SetInformationJobObject(job, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        with (out / "provider.log").open("xb") as log:
            worker = subprocess.Popen([str(exe), "serve"], cwd=out, env=env, stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=subprocess.STDOUT, creationflags=(
                                          0x4 | subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS))
            handle = int(getattr(worker, "_handle"))  # Popen retains the kernel process handle, not just the PID.
            if not kernel.AssignProcessToJobObject(job, handle):
                raise c.WinError(c.get_last_error())
            status = resume(handle)
            if status != 0:
                raise OSError(f"could not resume owned Ollama ({status})")
            yield OwnedProcess(worker, job, kernel)
    finally:
        if not kernel.CloseHandle(job):
            raise c.WinError(c.get_last_error())
        if worker is not None:
            if worker.poll() is None:
                worker.kill()  # Also handles assignment failure on the still-suspended exact child.
            worker.wait(5)
