"""ARM64 voice activity detection, echo cancellation and PCM conversion. Standard Python, private pipes only."""

import contextlib
import os
import select
import struct
import subprocess
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
LIB = BASE / "speech-arm64"


class Pipe:
    def __init__(self, args):
        launch = [
            str(LIB / "lib" / "ld-linux-aarch64.so.1"),
            "--library-path",
            str(LIB / "lib"),
            str(LIB / "lx06-speech"),
            *map(str, args),
        ]
        self.p = subprocess.Popen(
            launch,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent", "LANG": "C"},
            bufsize=0,
        )
        for f in (self.p.stdin, self.p.stdout):
            os.set_blocking(f.fileno(), False)

    def request(self, data, size=None, timeout=3.0):
        end = time.monotonic() + timeout
        data = memoryview(data)
        read = self.p.stdout.fileno()
        write = self.p.stdin.fileno()
        answer = bytearray()
        while data or size is None or len(answer) < size:
            wait = end - time.monotonic()
            if wait <= 0:
                raise TimeoutError("本地语音超时。")
            if data:
                if select.select([], [write], [], wait)[1]:
                    data = data[os.write(write, data) :]
            elif select.select([read], [], [], wait)[0]:
                count = (size - len(answer)) if size is not None else 4096
                part = os.read(read, count)
                if not part:
                    raise OSError("本地语音进程已关闭。")
                answer.extend(part)
                if size is None:
                    if len(answer) > 16384:
                        raise ValueError
                    if part.endswith(b"\n"):
                        break
        return bytes(answer)

    def close(self):
        p = getattr(self, "p", None)
        if p is None:
            return
        self.p = None
        with contextlib.suppress(OSError):
            p.stdin.close()
        try:
            p.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()
        p.stdout.close()

    def __del__(self):
        with contextlib.suppress(Exception):
            self.close()


class LinuxInput(Pipe):
    def __init__(self):
        super().__init__(["--front", LIB / "silero16.f32", LIB / "profile.f32"])
        self.laststats = {}
        self.count = 0
        self.refcount = 0

    def process(self, data):
        if len(data) != 2560:
            raise ValueError("需要同版本的双向音频程序。")
        result = self.request(data, 1288)
        mask, energy = struct.unpack_from("<If", result)
        self.laststats = {"neural": bool(mask & 4), "echo": bool(mask & 8), "voice": energy}
        self.count += 1
        self.refcount += bool(mask & 2)
        return result[8:], bool(mask & 1), bool(mask & 2)


class MonoConverter(Pipe):
    """High-pass and normalize the accepted phrase without loading the ASR model."""

    def __init__(self):
        super().__init__(["--mono"])

    def convert(self, samples):
        if not 6400 <= len(samples) <= 1920000 or len(samples) % 4:
            raise ValueError
        packet = struct.pack("<I", len(samples) // 4) + samples
        return self.request(packet, size=len(samples) // 2, timeout=3.0)
