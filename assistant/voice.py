"""Single foreground voice controller. Sleep, close, mute or reconnect releases audio."""

import fcntl
import json
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import assistant as app
from diagnostics import trace
from keys_local import HOME, get
from lease import Lease, verify_restoration
from playback_gate import wait_for_player as wait_for_player
from recall import SessionMemory, WakeMemory
from speech_service import SpeechOptions
from voice_transport import channel


def mark(stage):
    # The desktop panel receives local statuses only. No raw transcript files.
    try:
        if os.getenv("LX06_PANEL") == "1":
            os.write(
                1, (json.dumps(dict(kind="stage", message=stage), ensure_ascii=False) + "\n").encode()
            )
        else:
            print(stage, flush=True)
    except BrokenPipeError:
        pass


def stop(p):
    if p and p.stdin and not p.stdin.closed:
        try:
            p.stdin.close()
        except OSError:
            pass
    if p and p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=4)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


def control_panel():
    # If the window closes unexpectedly, do not leave a hidden microphone session.
    def commands():
        while True:
            line = os.read(0, 64)
            if not line or b"stop" in line:
                os.kill(os.getpid(), signal.SIGTERM)
                return

    threading.Thread(target=commands, daemon=True).start()


def handover(fd, dialog, reply):
    """Actions must disarm the watcher's stopReply on the same wake first."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", dialog):
        return False
    data = ("take " + dialog + "\n").encode()
    if os.write(fd, data) != len(data):
        return False
    if not select.select([reply], [], [], 2.4)[0]:
        return False
    return reply.readline(192) == ("ok " + dialog + "\n").encode()


def watch(proc, options=SpeechOptions()):
    pressure = None
    if app.ARM_LINUX:
        from host_budget import Pressure, admit

        pressure = Pressure()
    worker = None
    latest = ""
    folder = ""
    try:
        for row in proc.stdout:
            if pressure:
                pressure.check()
            msg = json.loads(row)
            kind = msg["kind"]
            if kind == "factory" or (Path(os.environ["LX06_HOME"]) / "factory.request").exists():
                mark("正在交还原生小爱。")
                return
            if kind in {"ready", "new", "native", "ai", "cancel", "granted", "refused", "stop"}:
                trace(os.environ["LX06_HOME"], "watch_" + kind)
            if worker is not None and worker.poll() is not None:
                stop(worker)
                worker = None
            if kind == "ping":
                continue
            if kind in ("granted", "refused"):
                if (
                    worker
                    and worker.poll() is None
                    and latest == msg.get("id")
                    and not worker.stdin.closed
                ):
                    try:
                        worker.stdin.write(
                            (("ok " if kind == "granted" else "no ") + latest + "\n").encode()
                        )
                        worker.stdin.close()
                    except (BrokenPipeError, OSError):
                        pass
                continue
            if kind == "busy":
                raise RuntimeError("助手已经在运行，请先关闭原窗口。")
            if kind == "ready":
                folder = msg.get("text", "")
                if not re.fullmatch(r"lx06-voice\.[A-Za-z0-9]{6,18}", folder):
                    raise RuntimeError("音箱与语音主机版本不匹配。")
                mark("已就绪。喊「小爱同学」后直接提问。")
            if kind in ("new", "native", "cancel", "ai"):
                stop(worker)
                worker = None
            if kind == "native":
                mark("已就绪。音箱这次沿用内置功能，未重复执行。")
            if kind == "cancel":
                WakeMemory(Path(os.environ["LX06_HOME"]), os.getpid()).clear()
                mark("已结束当前话题。")
            if kind == "ai":
                q = re.sub(r"^小爱同学[，, ]*", "", msg["text"].strip())
                if not q or not folder:
                    continue
                latest = msg["id"]
                if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", latest):
                    continue
                if pressure:
                    admit()
                fd = proc.stdin.fileno()
                worker = subprocess.Popen(
                    [str(host_python()), "-B", str(Path(__file__).resolve()), "--task", *options.args],
                    stdin=subprocess.PIPE,
                    pass_fds=(fd,),
                )
                worker.stdin.write(json.dumps([q, latest, folder, fd]).encode() + b"\n")
                worker.stdin.flush()
        if proc.wait(timeout=5) or not folder:
            raise RuntimeError("连接中断或音频共享启动失败。")
    finally:
        stop(worker)


def host_python():
    wrapper = Path(__file__).resolve().parent / "runtime" / "bin" / "python"
    return wrapper if app.ARM_LINUX and wrapper.is_file() else sys.executable


def run(options=SpeechOptions()):
    if app.ARM_LINUX:
        from host_budget import admit, lower_priority

        if not options.cloud_input:
            raise RuntimeError("此轻量包需要显式开启 DeepSeek 转写，请按随包说明启动。")
        admit()
        lower_priority()
    if not get("deepseek"):
        raise RuntimeError("请先在语音主机上配置 DeepSeek 密钥。")
    mark(options.notice())
    with open(__file__, "r") as lock, tempfile.TemporaryDirectory(prefix="lx06-session-") as td:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有语音窗口在运行。")
        os.environ["LX06_HOME"] = td
        os.environ["LX06_KEYS"] = str(HOME)
        if os.getenv("LX06_PANEL") == "1":
            control_panel()
        s = app.probe()
        if s["partial"]:
            raise RuntimeError("请先恢复原厂音频。")
        if not s["mic"]:
            raise RuntimeError("音箱已静音，未开始对话。")
        enable = not s["shared"]
        try:
            mark("正在准备音频通道，请稍候。")
            with SessionMemory(td), Lease(enable) as proc:
                try:
                    watch(proc, options)
                finally:
                    mark("正在关闭语音并检查音箱。")
        finally:
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)
            mark(verify_restoration(enable))


def main():
    options = SpeechOptions.from_args(sys.argv[1:])
    if "--task" in sys.argv:
        from duplex import Conversation

        # Only the wake worker borrows the launcher's authenticated channel.
        app.audio.SSH = channel(app.audio.SSH)
        q, dialog, folder, fd = json.loads(sys.stdin.buffer.readline(8192))

        def acquire():
            try:
                return handover(fd, dialog, sys.stdin.buffer)
            except OSError:
                return False

        try:
            memo = WakeMemory(os.environ["LX06_HOME"], os.getppid())
            c = Conversation(
                os.environ["LX06_HOME"], mark, acquire=acquire, memo=memo, agent=True, speech=options
            )
            c.start_model()
            c.launch(q, dialog, folder, None)
        finally:
            os.close(fd)
    else:
        run(options)


if __name__ == "__main__":

    def finish(*_):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        raise SystemExit

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, finish)
    try:
        main()
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
        ImportError,
        TimeoutError,
    ) as exc:
        msg = str(exc) if isinstance(exc, RuntimeError) else "请检查音箱、网络和本地组件。"
        mark("未完成。" + msg)
        sys.exit(1)
