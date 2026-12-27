"""A private, bounded SSH link. The audio source is the speaker, never the Mac mic."""

import base64
import hashlib
import json
import queue
import re
import subprocess
import threading
import time
from pathlib import Path

import assistant as app

# The Go admission handshake checks alarm, call, playback and the physical
# wake on this same channel. Opening the channel itself never starts audio.
from duplex_audio import PACKET

BOOT = (
    app.DEVICE
    + r"""
for path in $paths; do test "$path" -ef "$d/$(basename "$path")" || exit 41;done
audio_ready || exit 42
test "$(/etc/init.d/pns mic_get)" = on && test ! -f /tmp/mipns/mute || exit 43
test "$(voip_helper -e query)" = idle || exit 44
"""
)


def command(folder, dialog):
    if not re.fullmatch(r"lx06-voice\.[A-Za-z0-9]{6,18}", folder) or not re.fullmatch(
        r"[a-zA-Z0-9_-]{1,128}", dialog
    ):
        raise ValueError("无效的本次会话。")
    digest = hashlib.sha256(Path(__file__).with_name("lx06-route").read_bytes()).hexdigest()
    return (
        BOOT
        + f"""
bin=/tmp/{folder}/route
test -x "$bin" && test ! -L "$bin" || exit 41
test "$(sha256sum "$bin" | cut -d' ' -f1)" = {digest}
export GOMAXPROCS=1 GOMEMLIMIT=12MiB
exec "$bin" duplex {dialog}
"""
    )


class SpeakerLink:
    def __init__(self, proc):
        self.proc = proc
        self.q = queue.Queue(maxsize=32)
        self.closing = threading.Event()
        self.tx = threading.Lock()
        self.ready = False
        self.wake = ""
        self.supports_transfer = False
        self.preparable = False
        self.streaming = False
        self.rx = threading.Thread(target=self._read, daemon=True)
        self.rx.start()

    @classmethod
    def connect(cls, folder, dialog):
        return cls(
            subprocess.Popen(
                app.audio.SSH + [command(folder, dialog)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        )

    def _read(self):
        try:
            while not self.closing.is_set():
                tag = self.proc.stdout.read(1)
                if not tag:
                    break
                if tag in (b"\x00", b"\x01"):
                    size = PACKET if tag == b"\x00" else PACKET // 2
                    chunk = self.proc.stdout.read(size)
                    if len(chunk) != size:
                        break
                    v = {"kind": "audio", "pcm": chunk}
                else:
                    raw = tag + self.proc.stdout.readline(10000)
                    if not raw.endswith(b"\n"):
                        break
                    if not raw.startswith(b"{"):
                        continue
                    v = json.loads(raw)
                    if not isinstance(v, dict) or not isinstance(v.get("kind"), str):
                        break
                    if v["kind"] == "audio":
                        v["pcm"] = base64.b64decode(v["pcm"], validate=True)
                        if len(v["pcm"]) != PACKET:
                            break
                self.q.put(v, timeout=0.3)
        except (ValueError, OSError, queue.Full, KeyError):
            pass
        finally:
            try:
                self.q.put({"kind": "closed"}, timeout=0.2)
            except queue.Full:
                pass

    def event(self, timeout=0.1):
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return {"kind": "closed" if self.proc.poll() is not None else "tick"}

    def send(self, op, n=0, text=""):
        with self.tx:
            if self.proc.poll() is not None or self.closing.is_set():
                return False
            try:
                self.proc.stdin.write(
                    (
                        json.dumps(dict(op=op, n=n, text=text, sums=True), ensure_ascii=False) + "\n"
                    ).encode()
                )
                self.proc.stdin.flush()
                return True
            except (OSError, ValueError):
                return False

    def wait_ready(self, timeout=8):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            ev = self.event(0.2)
            if ev["kind"] == "ready":
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ev.get("wake", "")):
                    return "expired"
                self.supports_transfer = ev.get("transfer") is True
                self.preparable = ev.get("prepare") is True
                self.streaming = ev.get("pcm") is True
                self.prelisten = ev.get("input") is True
                self.wake = ev["wake"]
                self.ready = True
                threading.Thread(target=self._pulse, daemon=True).start()
                return "ready"
            if ev["kind"] == "closed":
                try:
                    code = self.proc.wait(timeout=0.3)
                except subprocess.TimeoutExpired:
                    return "closed"
                return {
                    41: "unmounted",
                    42: "not_ready",
                    43: "muted",
                    44: "call",
                    45: "gate_busy",
                    255: "disconnected",
                }.get(code, "closed")
            if ev["kind"] != "tick":
                return ev["kind"]
        return "timeout"

    def drain_for_media(self, sequence):
        if not self.supports_transfer or not self.send("handoff", sequence):
            return False
        end = time.monotonic() + 14
        while time.monotonic() < end:
            ev = self.event(0.2)
            if ev["kind"] == "drained":
                return ev.get("n", 0) == sequence
            if ev["kind"] not in ("tick", "audio", "playing", "part", "cut", "done"):
                return False
        return False

    def _pulse(self):
        while not self.closing.wait(0.6):
            if not self.send("ping"):
                return

    def close(self):
        if self.closing.is_set():
            return
        self.send("close")
        self.closing.set()
        with self.tx:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.rx.join(timeout=0.5)
        self.proc.stdout.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
