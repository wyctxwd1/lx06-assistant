"""Single per-wake Go client; bounded private pipes, no HTTP listener."""

import contextlib
import json
import os
import selectors
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

from keys_local import HOME
from runtime_paths import CORE


class SessionModel:
    def __init__(self, home, program=None):
        self.home = Path(home)
        self.limit = 256 * 1024
        self.program = program or [str(CORE), "--voice"]
        self.proc = None
        self.lock = threading.Lock()
        self.closed = threading.Event()

    def _start(self):
        if self.closed.is_set():
            raise InterruptedError
        env = {
            **os.environ,
            "LX06_HOME": str(self.home),
            "LX06_KEYS": os.getenv("LX06_KEYS") or str(HOME),
        }
        self.proc = subprocess.Popen(
            self.program,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        for f in (self.proc.stdin, self.proc.stdout):
            os.set_blocking(f.fileno(), False)

    def _stop(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        if p.poll() is None:
            with contextlib.suppress(OSError):
                p.terminate()
            try:
                p.wait(timeout=0.4)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        p.stdin.close()
        p.stdout.close()

    def request(self, step, cancel, deadline, *, preview=None, audio=None):
        if preview is not None:
            step = {**step, "preview": True}
        line = json.dumps(step, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"
        if len(line) >= self.limit:
            raise ValueError("请求过长")
        with self.lock:
            if cancel.is_set() or self.closed.is_set():
                raise InterruptedError
            if self.proc is None or self.proc.poll() is not None:
                self._stop()
                self._start()
            p = self.proc
            try:
                return exchange(
                    p.stdout.fileno(),
                    p.stdin.fileno(),
                    [memoryview(line)],
                    cancel,
                    self.closed,
                    deadline,
                    preview,
                    audio,
                )
            except (OSError, ValueError, EOFError, subprocess.SubprocessError) as exc:
                self._stop()
                if isinstance(exc, (InterruptedError, TimeoutError)):
                    raise
                raise RuntimeError("模型连接已结束。") from None

    def close(self):
        self.closed.set()
        with self.lock:
            self._stop()


def exchange(reader, writer, pieces, cancel, closed, deadline, preview, audio):
    with selectors.DefaultSelector() as sel:
        sel.register(writer, selectors.EVENT_WRITE)
        buf = bytearray()
        while True:
            if cancel.is_set() or closed.is_set():
                raise InterruptedError
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            for key, _ in sel.select(min(left, 0.035)):
                if key.events & selectors.EVENT_WRITE:
                    data = pieces[0]
                    pieces[0] = data[os.write(writer, data) :]
                    if not pieces[0]:
                        pieces.pop(0)
                    if not pieces:
                        sel.unregister(writer)
                        sel.register(reader, selectors.EVENT_READ)
                else:
                    chunk = os.read(reader, 16384)
                    if not chunk:
                        raise EOFError()
                    buf.extend(chunk)
                    if len(buf) > 262144:
                        raise ValueError
                    while b"\n" in buf:
                        frame, _, buf = buf.partition(b"\n")
                        out = json.loads(frame)
                        if not isinstance(out, dict):
                            raise ValueError
                        if "audio" in out:
                            blob = out["audio"]
                            if (
                                audio is None
                                or set(out) != {"audio"}
                                or not isinstance(blob, str)
                                or len(blob) > 5120
                            ):
                                raise ValueError
                            if not closed.is_set() and not cancel.is_set():
                                audio(blob)
                            continue
                        if "preview" not in out:
                            if buf:
                                raise ValueError
                            return out
                        text = out["preview"]
                        if (
                            set(out) != {"preview"}
                            or preview is None
                            or not isinstance(text, str)
                            or not (1 <= len(text) <= 34)
                        ):
                            raise ValueError
                        if not closed.is_set() and not cancel.is_set():
                            preview(text)
                        preview = None


class WakeCloud:
    """One HTTPS connection pool per wake, private reply channel per request.

    No listening port or filesystem socket. TTS backpressure cannot prevent
    a concurrent ASR result. A caller cancels by closing its own channel.
    """

    binary_input = True

    def __init__(self, home, program=None):
        self.home = Path(home)
        self.program = program or [str(CORE), "--session"]
        self.lock = threading.Lock()
        self.proc = None
        self.channel = None
        self.closed = threading.Event()

    def _open(self, kind, fd):
        with self.lock:
            if self.closed.is_set():
                raise InterruptedError
            if self.proc is None or self.proc.poll() is not None:
                if self.channel:
                    self.channel.close()
                ctl, child = socket.socketpair()
                with child:
                    try:
                        self.proc = subprocess.Popen(
                            self.program,
                            stdin=child,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            env={
                                **os.environ,
                                "LX06_HOME": str(self.home),
                                "LX06_KEYS": os.getenv("LX06_KEYS") or str(HOME),
                            },
                        )
                    except BaseException:
                        ctl.close()
                        raise
                ctl.settimeout(0.5)
                self.channel = ctl
                self.ready = threading.Event()
            if socket.send_fds(self.channel, [kind], [fd]) != 1:
                raise OSError
            return self.ready

    def _ack(self, local, kind, ready, cancel, deadline):
        # The first process may still be loading. Do not replay any body.
        # A new wake or cancellation must not wait for a stalled cold start.
        limit = min(deadline, time.monotonic() + (1.2 if ready.is_set() else 3.0))
        with selectors.DefaultSelector() as sel:
            sel.register(local, selectors.EVENT_READ)
            while not cancel.is_set() and not self.closed.is_set():
                left = limit - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                if not sel.select(min(left, 0.035)):
                    continue
                if local.recv(1) != kind:
                    raise ConnectionError
                ready.set()
                return
            raise InterruptedError

    def request(self, step, cancel, deadline, *, preview=None, audio=None):
        if cancel.is_set() or self.closed.is_set():
            raise InterruptedError
        if time.monotonic() >= deadline:
            raise TimeoutError
        if isinstance(step, bytes):
            if preview or audio or not 3200 <= len(step) <= 960000 or len(step) % 2:
                raise ValueError("无效的转写片段")
            kind, body = b"A", step
        else:
            kind = b"T" if audio is not None else b"M"
            if preview is not None:
                step = {**step, "preview": True}
            body = json.dumps(step, separators=(",", ":"), ensure_ascii=False).encode()
            if len(body) > (4096 if audio is not None else 256 * 1024):
                raise ValueError("请求过长")
        local, peer = socket.socketpair()
        with local:
            try:
                with peer:
                    ready = self._open(kind, peer.fileno())
                    # Transfer ownership before the last local reference to
                    # the passed descriptor goes away. No operation sent yet.
                    local.setblocking(False)
                    self._ack(local, kind, ready, cancel, deadline)
                fd = local.fileno()
                parts = [memoryview(struct.pack("!I", len(body))), memoryview(body)]
                return exchange(fd, fd, parts, cancel, self.closed, deadline, preview, audio)
            except (InterruptedError, TimeoutError):
                raise
            except (OSError, ValueError, EOFError, subprocess.SubprocessError):
                raise RuntimeError("本次云端请求已结束。") from None

    def close(self):
        self.closed.set()
        with self.lock:
            if self.channel is not None:
                self.channel.close()
                self.channel = None
            p, self.proc = self.proc, None
        if p is not None:
            try:
                p.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
