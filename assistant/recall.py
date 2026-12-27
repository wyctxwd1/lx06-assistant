"""One bounded Mac RAM slot. No audio, transcripts on disk, scheduled tasks or TCP.
The socket lives in voice.py's private per-launch temporary directory.
"""

import json
import os
import re
import socket
import stat
import threading
import time
from pathlib import Path

TTL = 600
LIMIT = 60000
SKIP = re.compile(
    r"密码|口令|秘钥|密钥|银行卡|验证码|家庭住址|身份证|手机号|cookie|token|sk-|[0-9]{7,}|这段别记|别记住|不要记住|不要保存|不要记录|别记录",
    re.I,
)


def snapshot(book):
    name = book.get("Active")
    topic = next((t for t in (book.get("Topics") or []) if name and t.get("Name") == name), None)
    if not topic:
        return {}
    turns = []
    for t in (topic.get("Turns") or [])[-10:]:
        q, a = t.get("Q", ""), t.get("A", "")
        if not isinstance(q, str) or not isinstance(a, str) or not q or not a or t.get("Device"):
            continue
        if SKIP.search(q + a):
            return {}
        turns.append(
            {
                "Q": q[:500],
                "At": t.get("At") if type(t.get("At")) is int else 0,
                "A": a[:800],
                "Interrupted": bool(t.get("Interrupted")),
                "Public": t.get("Public") is True,
                "Draft": bool(t.get("Draft")),
                "Cursor": min(len(a), max(0, t.get("Cursor", 0))) if type(t.get("Cursor")) is int else 0,
            }
        )
    if not turns:
        return {}
    label = "上次交谈"
    return {"Active": label, "Topics": [{"Name": label, "At": int(time.time()), "Turns": turns}]}


def _read(sock):
    with sock.makefile("rb") as f:
        data = f.readline(LIMIT + 1)
    if not data.endswith(b"\n") or len(data) > LIMIT:
        raise ValueError("bad frame")
    return json.loads(data)


def _send(sock, data):
    msg = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(msg) > LIMIT:
        raise ValueError("frame too large")
    sock.sendall(msg)


class SessionMemory:
    """Lives only in the voice controller. Unlinked along with the private
    session dir. Never write audio or chat text to a file."""

    def __init__(self, home, ttl=TTL):
        self.path = Path(home) / "chat.sock"
        self.ttl = ttl
        self.stop = threading.Event()

    def __enter__(self):
        st = self.path.parent.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise PermissionError
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(str(self.path))
        self.server.listen(3)
        self.server.settimeout(0.25)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        return self

    def serve(self):
        saved = {}
        expires = 0
        while not self.stop.is_set():
            if time.monotonic() >= expires:
                saved = {}
            try:
                conn, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.25)
                msg = None
                try:
                    msg = _read(conn)
                    if time.monotonic() >= expires:
                        saved = {}
                    if msg == "read":
                        _send(conn, saved)
                    elif msg == "available":
                        _send(conn, bool(saved))
                    elif msg == "clear":
                        saved = {}
                        _send(conn, True)
                    elif isinstance(msg, dict):
                        saved = snapshot(msg)
                        expires = time.monotonic() + self.ttl
                        _send(conn, bool(saved))
                except (OSError, ValueError, TypeError, AttributeError):
                    pass
                finally:
                    msg = None
        saved.clear()

    def __exit__(self, *_):
        self.stop.set()
        self.server.close()
        self.thread.join(0.7)
        self.path.unlink(missing_ok=True)


class WakeMemory:
    def __init__(self, home, owner):
        self.path = Path(home) / "chat.sock"
        self.owner = owner

    def _call(self, msg):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.4)
            client.connect(str(self.path))
            _send(client, msg)
            return _read(client)

    def load(self):
        try:
            data = self._call("read")
            if isinstance(data, dict):
                t = (data.get("Topics") or [{}])[0]
                if 0 <= time.time() - t.get("At", 0) < TTL:
                    return snapshot(data)
        except (OSError, TypeError, ValueError, AttributeError):
            pass
        return {}

    def clear(self):
        try:
            self._call("clear")
        except (OSError, ValueError):
            pass

    def available(self):
        try:
            return self._call("available") is True
        except (OSError, ValueError):
            return False

    def save(self, book):
        try:
            return self._call(snapshot(book)) is True
        except (OSError, ValueError):
            return False
