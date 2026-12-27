"""Local-only ARM64 smoke check. Never starts the voice session or looks at real keys."""

import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from host_budget import admit, lower_priority
from runtime_paths import ARM_LINUX, CORE, ROOT


def require(ok, what):
    if not ok:
        raise RuntimeError("预检未通过，" + what)


def check_turns(scratch):
    """In-memory controller checks. No account, audio, SSH, or external tools."""
    from duplex import Conversation
    from speech_service import SpeechOptions

    class Quiet:
        count = 0

    class Player:
        def __init__(self):
            self.steps = []

        def send(self, op, n=0, *args):
            self.steps.append((op, n))
            return True

    class Local:
        def request(self, step, *args, **kwargs):
            return {"answer": "本地测试句。"}

        def close(self):
            pass

    def never(*args, **kwargs):
        raise RuntimeError("本地会话不允许设备访问")

    p = Player()
    c = Conversation(
        scratch,
        lambda _: None,
        frontend=Quiet(),
        recognize=never,
        execute=never,
        acquire=lambda: False,
        receipt=never,
        agent=True,
        speech=SpeechOptions("deepseek", "stella"),
    )
    c.model = Local()
    c.speech.start = lambda player, number, turn: player.send("start", number)

    def finish():
        require(c.pending and c.pending.result(timeout=3) and c.poll(p), "对话提交")

    try:
        c.accept(p, "请先听我说完，这只是一次测试。")
        c.accept(p, "他问我能不能打开电视。")
        require(c.listening_long and not c.pending and not p.steps, "临时保留分段语音")
        c.accept(p, "我说完了")
        finish()
        require(c.turn.narration and not c.action and p.steps == [("start", 1)], "分段输入不能授权操作")
        c.held = True
        c.mode = "playing"
        original = c.turn
        c.accept(p, "先停一下")
        require(c.suspended and c.held, "保留暂停位置")
        c.accept(p, "继续")
        require(c.turn is original and p.steps[-1] == ("release", 1), "仅释放原来的播放器")
        c.held = True
        c.accept(p, "原来的地点")
        c.pending.result(timeout=3)
        prior = c.turn
        c.accept(p, "换个地方")
        finish()
        require(
            prior.cancel.is_set()
            and c.turn.revisions == ("原来的地点",)
            and p.steps[-2:] == [("interrupt", 1), ("start", 2)],
            "连续改口",
        )
    finally:
        c.close()


def check():
    require(ARM_LINUX and sys.byteorder == "little", "需要小端 Linux ARM64")
    require(sys.version_info >= (3, 11), "请使用 Python 3.11 或更高版本")
    print(f"架构 {platform.machine()}，Python {sys.version.split()[0]}，启动前可用 {admit()} MiB")
    lower_priority()
    ssh = shutil.which("ssh")
    print(
        "OpenSSH 客户端",
        (
            "已检测到"
            if ssh
            and "OpenSSH"
            in subprocess.run([ssh, "-V"], capture_output=True, timeout=3).stderr.decode(errors="ignore")
            else "缺少或未识别，真机连接前需配好"
        ),
    )
    with tempfile.TemporaryDirectory(prefix="lx06-check-") as scratch:
        os.environ.update(HOME=scratch, LX06_KEYS=scratch, LX06_HOME=scratch, LX06_PANEL="0")
        from threading import Event

        from agent_tools import TOOLS
        from model_session import WakeCloud
        from speech_linux import LinuxInput, MonoConverter

        def cli(cmd, data=b""):
            return subprocess.run(
                list(map(str, cmd)),
                input=data,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                check=True,
                timeout=8,
            ).stdout

        require(cli([ROOT / "lx06-route", "check"]) == b"ai", "音箱程序架构或执行权限")
        state = json.loads(cli([CORE, "--home"], b'{"op":"inventory"}'))
        require(state.get("status") == "unbound", "空用户目录应显示未绑定")
        frontend = LinuxInput()
        mono = MonoConverter()
        session = WakeCloud(Path(scratch))
        try:
            for i in range(65):
                sig, hit, playing = frontend.process(bytes(2560))
                require(not hit and not playing and len(sig) == 1280, "帧格式或静音检测")
            for i in (1, 9):
                pcm = mono.convert(bytes(64000 * i))
                require(len(pcm) == 32000 * i and not any(pcm), "云端识别前的音频转换")
            result = session.request({"snapshot": "offline_invalid"}, Event(), time.monotonic() + 5)
            require(bool(result.get("error")), "Go 通道应拒绝未知读取范围")
            if session.request(bytes(32000), Event(), time.monotonic() + 5).get("error") is None:
                raise RuntimeError("未配置测试密钥时不能发起云端请求。")
            check_turns(scratch)
            print("静默倾听、原位续播与连续改口通过，未执行任何外部操作。")
            print(f"零信号测试通过，已加载 {len(TOOLS)} 个工具声明。未使用麦克风、网络或现有会话。")
        finally:
            session.close()
            mono.close()
            frontend.close()


if __name__ == "__main__":
    try:
        check()
    except (RuntimeError, ValueError, OSError, ImportError, subprocess.SubprocessError) as e:
        raise SystemExit(
            "未能通过本地预检。" + (str(e) if isinstance(e, RuntimeError) else type(e).__name__)
        )
