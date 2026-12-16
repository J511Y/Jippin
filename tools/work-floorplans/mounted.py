"""Optional read-only Linux mount. One bounded pipe per POSIX host process."""

import atexit
from contextlib import suppress
import json
import os
import select
import subprocess
import threading
import time

# Fixed reader with no network or credentials. Paths travel over stdin only.
READ = """
import json, os, stat, sys, unicodedata

def nfc(s):
    return unicodedata.normalize("NFC",s)

def equivalents(fd, segment):
    key=nfc(segment)
    return [s for s in os.listdir(fd) if nfc(s)==key]

def exact(fd, segment, flags):
    flags |= os.O_NOFOLLOW
    try:
        return os.open(segment,flags,dir_fd=fd)
    except FileNotFoundError:
        # A Korean name can be decomposed on the host and composed in Work.
        names=equivalents(fd,segment)
        if len(names)!=1:
            raise
    try:
        return os.open(names[0],flags,dir_fd=fd)
    except FileNotFoundError:
        # On a mounted Mac folder even the first open of the listed spelling
        # may miss. Retry once only for the same, still unique NFC match.
        if names[0]==segment or equivalents(fd,segment)!=names:
            raise
        return os.open(names[0],flags,dir_fd=fd)

def read(parts):
    if not parts or any(s in ("",".","..") or "/" in s or chr(92) in s for s in parts):
        raise ValueError()
    if nfc(parts[-1]).lower() not in ("준공도면.jpg","준공도면.jpeg","준공도면.png"):
        raise ValueError()
    fd=os.open("/plans",os.O_DIRECTORY)
    try:
        for segment in parts[:-1]:
            child=exact(fd,segment,os.O_DIRECTORY)
            os.close(fd)
            fd=child
        file_fd=exact(fd,parts[-1],os.O_RDONLY|os.O_NONBLOCK)
    finally:
        os.close(fd)
    with os.fdopen(file_fd,"rb") as f:
        info=os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0<info.st_size<=33554432:
            raise ValueError()
        data=f.read(info.st_size+1)
        if len(data)!=info.st_size or info.st_mtime_ns!=os.fstat(f.fileno()).st_mtime_ns:
            raise ValueError()
        return data

for line in sys.stdin.buffer:
    try:
        data=read(json.loads(line))
    except (OSError,ValueError,TypeError):
        data=b""
    sys.stdout.buffer.write(len(data).to_bytes(4,"big"))
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    del data
"""

_lock = threading.Lock()
_reader = None


@atexit.register
def close():
    global _reader
    if _reader is not None:
        proc, _reader = _reader, None
        with suppress(OSError):
            proc.stdin.close()
        proc.stdout.close()
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=1)


def _receive(pipe, size, deadline):
    data = bytearray()
    while len(data) < size:
        if not select.select([pipe], [], [], max(0, deadline - time.monotonic()))[0]:
            raise TimeoutError("reader timeout")
        part = os.read(pipe.fileno(), min(65536, size - len(data)))
        if not part:
            raise OSError("reader disconnected")
        data.extend(part)
    return bytes(data)


def _request(payload):
    global _reader
    if _reader is None:
        _reader = subprocess.Popen(
            [
                os.environ["WORK_DOCKER_BIN"],
                "exec",
                "-i",
                "jippin-plan-reader",
                "python",
                "-I",
                "-c",
                READ,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    deadline = time.monotonic() + 4
    _reader.stdin.write(payload)
    _reader.stdin.flush()
    size = int.from_bytes(_receive(_reader.stdout, 4, deadline), "big")
    if size > 33554432:
        raise OSError("invalid frame")
    return _receive(_reader.stdout, size, deadline)


def mounted_bytes(path):
    parts = path.split("/")
    if any(p in ("", ".", "..") or any(ch in p for ch in "\\:\0") for p in parts):
        raise ValueError("path")
    payload = json.dumps(parts).encode() + b"\n"
    if len(payload) > 4096:
        raise ValueError("path length")
    with _lock:
        try:
            data = _request(payload)
        except (OSError, ValueError, subprocess.SubprocessError):
            close()
            raise OSError("read failed") from None
    if not data:
        raise OSError("file unavailable")
    return data
