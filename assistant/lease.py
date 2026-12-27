"""One SSH lifetime for the watcher and this launch's audio bindings."""

import hashlib
import io
import subprocess
import tarfile
import threading
import time
from pathlib import Path

import assistant as app
from voice_transport import channel


def package(binary, shared):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as tar:
        for name, body in [("route", binary), ("shared.tar", shared)]:
            if not body:
                continue
            info = tarfile.TarInfo(name)
            info.mode = 0o700 if name == "route" else 0o600
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    return data.getvalue()


def command(data):
    # The existing device.sh implementation is used only in a subshell.
    # That keeps its mount rollback trap separate from the outer lease.
    return (
        app.DEVICE
        + r"""
test "$(uname -m)" = aarch64
test "$(awk '/^MemAvailable:/{print $2}' /proc/meminfo)" -gt 24576
exec 8</tmp/mico_aivs_lab
flock -n 8 || { echo '{"kind":"busy"}';exit 1; }
work=$(mktemp -d /tmp/lx06-voice.XXXXXX)
owned=0
release_voice() {
    trap - EXIT
    trap '' HUP INT TERM
    cd /
    for item in route bundle shared.tar;do
        if [ -f "$work/$item" ];then rm "$work/$item" || :;fi
    done
    for clip in "$work"/voice-*.mp3;do
        if test -f "$clip" && test ! -L "$clip"; then rm "$clip" || :;fi
    done
    rmdir "$work" || :
    if [ "$owned" = 1 ];then
        n=0
        while pidof arecord >/dev/null && [ "$n" -lt 20 ];do sleep .15;n=$((n+1));done
        (restore_audio) >/dev/null 2>&1
        printf '%s\n' '{"kind":"restored"}'
    fi
}
trap release_voice EXIT
trap 'exit 1' HUP INT TERM
head -c """
        + str(len(data))
        + r""" > "$work/bundle"
test "$(sha256sum "$work/bundle" | cut -d' ' -f1)" = """
        + hashlib.sha256(data).hexdigest()
        + r"""
tar -xf "$work/bundle" -C "$work"
rm "$work/bundle"
if [ -f "$work/shared.tar" ];then
    test ! -e "$d"
    ( apply_audio < "$work/shared.tar" ) >/dev/null
    owned=1
    rm "$work/shared.tar"
fi
for path in $paths;do test "$path" -ef "$d/$(basename "$path")";done
audio_ready
export GOMAXPROCS=1 GOMEMLIMIT=12MiB
"$work/route" trial
"""
    )


class Lease:
    def __init__(self, enable):
        self.enable = enable
        self.done = threading.Event()
        self.proc = None

    def __enter__(self):
        shared = app.audio.build() if self.enable else None
        data = package(Path(__file__).with_name("lx06-route").read_bytes(), shared)
        self.proc = subprocess.Popen(
            channel(app.audio.SSH, master=True)[:-1]
            + [
                "-o",
                "ServerAliveInterval=4",
                "-o",
                "ServerAliveCountMax=2",
                app.audio.SSH[-1],
                command(data),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
            th = threading.Thread(target=self.beat, daemon=True)
            th.start()
            self.thread = th
            return self.proc
        except BaseException:
            self.finish()
            raise

    def beat(self):
        try:
            while not self.done.wait(0.6):
                if self.proc.poll() is not None:
                    return
                self.proc.stdin.write(b"live\n")
                self.proc.stdin.flush()
        except (OSError, ValueError):
            pass

    def finish(self):
        self.done.set()
        if not self.proc:
            return
        if hasattr(self, "thread"):
            self.thread.join(0.4)
        p = self.proc
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(timeout=18)
        except subprocess.TimeoutExpired:
            p.terminate()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        p.stdout.close()

    def __exit__(self, *args):
        self.finish()


def verify_restoration(enable):
    for delay in (0.15, 0.7, 1.5):
        time.sleep(delay)
        try:
            s = app.probe()
        except (RuntimeError, OSError, subprocess.SubprocessError):
            continue
        if not s["partial"] and (not enable or not s["shared"]):
            return "已恢复原厂音频。" if not s["shared"] else "已退出，保留启动前的共享状态。"
    return "未能确认音频恢复。请检查连接，必要时点击恢复原厂音频。"
