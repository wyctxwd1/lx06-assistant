"""Single-request LX06 controller. No audio is fetched at startup."""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from functools import lru_cache

from runtime_paths import ARM_LINUX, CORE, ROOT

TOOLS = ROOT.parent / "LX06-音频共享"
sys.path.insert(0, str(TOOLS))
import audio  # noqa: E402  (lives next to this application)

DEVICE = (TOOLS / "device.sh").read_text()
PROBE = (
    DEVICE
    + """
audio_ready || { echo NOTREADY; exit 0; }
cnt=0
for path in $paths; do
    if test "$path" -ef "$d/$(basename "$path")"; then cnt=$((cnt+1)); fi
done
printf '%s %s ' "$cnt" "$(/etc/init.d/pns mic_get)"
awk '/^MemAvailable:/{print $2}' /proc/meminfo
"""
)
# Probe again in the same SSH session immediately before opening the microphone.
CAPTURE = (
    DEVICE
    + """
audio_ready
for path in $paths; do test "$path" -ef "$d/$(basename "$path")"; done
test "$(/etc/init.d/pns mic_get)" = on
test "$(voip_helper -e query)" = idle
idle_for_audio
timeout -t 8 -s KILL arecord -q -t raw -D noop -f S16_LE -r 16000 -c 1 --period-size 160 --buffer-size 480 -d 5
test "$(/etc/init.d/pns mic_get)" = on
"""
)


def probe():
    out = audio.remote(PROBE).decode().strip()
    m = re.fullmatch(r"([0-3]) (on|off) (\d+)", out)
    if not m:
        raise RuntimeError("小爱语音服务还没就绪，请等它连上 Wi-Fi 再检查。")
    mounts, mic, mem = m.groups()
    return dict(
        shared=mounts == "3",
        partial=mounts in ("1", "2"),
        mic=mic == "on",
        memory=round(int(mem) / 1024, 1),
    )


def describe(s):
    if s["partial"]:
        return "音频配置不完整，请先恢复原厂音频。"
    return (
        "小爱已连接，"
        + ("音频共享已开启" if s["shared"] else "正在使用原厂音频")
        + ("，麦克风已打开。" if s["mic"] else "，麦克风已静音。")
    )


@lru_cache(maxsize=1)
def recognizer():
    if ARM_LINUX:
        raise RuntimeError("此版本使用 DeepSeek 语音识别。")
    import sherpa_onnx

    return sherpa_onnx.OfflineRecognizer.from_paraformer(
        paraformer=str(ROOT / "model/model.int8.onnx"),
        tokens=str(ROOT / "model/tokens.txt"),
        num_threads=3,
        sample_rate=16000,
        provider="cpu",
    )


def transcribe(pcm):
    if ARM_LINUX:
        raise RuntimeError("此版本使用 DeepSeek 语音识别。")
    import numpy as np

    if len(pcm) < 3200 or len(pcm) % 2:
        raise ValueError("音频不完整，请重新试一次。")
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    if float(np.max(np.abs(samples))) < 0.001:
        return ""
    asr = recognizer()
    stream = asr.create_stream()
    stream.accept_waveform(16000, samples)
    asr.decode_stream(stream)
    return stream.result.text.strip()


def listen():
    if ARM_LINUX:
        raise RuntimeError("请使用受控的实时语音入口。")
    try:
        proc = subprocess.run(
            audio.SSH + [CAPTURE],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=16,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError("收音超时，已停止。")
    if proc.returncode or len(proc.stdout) != 160000:
        raise RuntimeError("收音未完成。请确认共享已开启、未静音，并暂停播放和通话。")
    return transcribe(proc.stdout)


def reply(text, when=None, get_state=probe):
    now = when or datetime.now()
    q = re.sub(r"[\s，。？！、.,!?]", "", text)
    if not q:
        return "没有听清，请再试一次。"
    if any(k in q for k in ("几点", "幾點", "时间", "時間", "几时")):
        return f"现在是{now.hour}点" + (f"{now.minute}分。" if now.minute else "整。")
    if any(k in q for k in ("几号", "日期", "星期", "周几", "礼拜", "几月")):
        return f"今天是{now.month}月{now.day}日，星期{'一二三四五六日'[now.weekday()]}。"
    if any(k in q for k in ("内存", "記憶體", "记忆体")):
        return f"音箱目前还有约{round(get_state()['memory'])}兆可用内存。"
    if any(k in q for k in ("状态", "麦克风", "共享", "连接情况")):
        return describe(get_state())
    if any(k in q for k in ("你好", "在吗", "你是谁", "能做什么", "帮助")):
        return "你好，我在。你可以问我现在几点、今天星期几，或者音箱还剩多少内存。"
    return "我目前只会报时、查日期和查看音箱状态。试试问我今天星期几。"


def respond(
    query,
    memory=False,
    search=False,
    *,
    spoken=False,
    staged=None,
    cancel=None,
    state=None,
    progress=None,
    step=None,
):
    query = query.strip()
    simple = re.sub(r"[\s，。？！、.,!?]", "", query)
    if (
        step is None
        and not search
        and (
            not simple
            or re.fullmatch(
                r"(现在|今天|现在是|今天是|请问现在)?(几点了?|几月几号|几号|星期几|周几|日期|时间)|"
                r"(小爱|小爱音箱|音箱)?(还剩多少内存|可用内存|剩余内存|内存还有多少|麦克风状态|状态|音箱状态|共享状态)",
                simple,
            )
        )
    ):
        return {"heard": query, "answer": reply(query), "source": "本地指令"}
    info = dict(
        text=query,
        memory=memory,
        mode="search" if search else "chat",
        native=True,
        spoken=spoken,
        live=spoken and staged is not None,
        propose=not spoken and not search,
    )
    if step is not None:
        info["step"] = step
    if info["live"] and memory:
        info["state"] = state or {}
    env = None if staged is None else {**os.environ, "LX06_HOME": str(staged)}
    data = json.dumps(info, ensure_ascii=False).encode()
    with contextlib.ExitStack() as stack:
        fds = ()
        if info["live"] and progress:
            reader, writer = os.pipe()
            stack.callback(os.close, reader)
            stack.callback(os.close, writer)
            os.set_blocking(reader, False)
            env["LX06_WEB_PROGRESS_FD"] = str(writer)
            fds = (writer,)
        proc = stack.enter_context(
            subprocess.Popen(
                [str(CORE)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env=env,
                pass_fds=fds,
            )
        )
        end = time.monotonic() + 29
        try:
            while True:
                if cancel and cancel.is_set():
                    return {"error": "本轮已被打断。"}
                if fds:
                    try:
                        for b in os.read(reader, 8):
                            if b in (83, 82):
                                progress(
                                    "正在处理 · 联网查证中"
                                    if b == 83
                                    else "正在处理 · 上次未核实，正在补查"
                                )
                    except BlockingIOError:
                        pass
                if time.monotonic() >= end:
                    raise RuntimeError("这次请求超时。")
                try:
                    raw, _ = proc.communicate(input=data, timeout=0.12)
                    break
                except subprocess.TimeoutExpired:
                    data = None
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    if proc.returncode:
        raise RuntimeError("问答进程执行失败。")
    answer = json.loads(raw)
    if answer.get("operation") and (search or (spoken and not info["live"])):
        raise ValueError("这次请求不允许操作音箱。")
    return {**answer, "heard": query}


def run(action, content, memory=False, search=False):
    result = {}
    if action in ("status", "enable", "restore"):
        state = probe()
        if action == "enable":
            if state["partial"]:
                raise RuntimeError("请先恢复原厂音频，再开启共享。")
            if not state["mic"]:
                raise RuntimeError("麦克风已静音，请先使用音箱的实体按键解除静音。")
            if not state["shared"]:
                audio.main("apply")
                state = probe()
                if not state["shared"]:
                    raise RuntimeError("共享未能启用，请先检查音箱状态。")
        if action == "restore" and (state["shared"] or state["partial"]):
            audio.main("restore")
            state = probe()
            if state["shared"] or state["partial"]:
                raise RuntimeError("还没恢复完成，请重新检查。")
        return dict(state=state, answer=describe(state))
    if action == "speak":
        if not content.strip():
            raise ValueError("请输入要播报的短句。")
        result["answer"] = content.strip()
    elif action in ("ask", "listen"):
        query = listen() if action == "listen" else content.strip()
        result.update(respond(query, memory, search, spoken=action == "listen"))
        if result.get("operation") and action == "ask" and not search:
            from native import approve
            from skills import decide, perform

            skill = decide(query, result.pop("operation"))
            if skill is None:
                result["answer"] = "这句我还不确定你想让我做什么，先没动。"
            else:
                outcome = perform(skill, confirmed=skill.confirm and approve(skill.label))
                result.update(answer=outcome.message, skip_speech=True)
    else:
        raise ValueError("未知操作。")
    return result


def main():
    action = sys.argv[1]
    data = json.load(sys.stdin)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            result = run(
                action, data.get("text", ""), data.get("memory", False), data.get("search", False)
            )
        if (
            result.get("answer")
            and not result.get("skip_speech")
            and (action == "speak" or (data.get("speak") and action in ("ask", "listen")))
        ):
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    sentence = result["answer"]
                    if action != "speak" and len(sentence) > 145:
                        sentence = sentence[:125] + "。完整内容请在电脑上查看。"
                    audio.speak(sentence)
                result["spoken"] = True
            except (OSError, ValueError, subprocess.SubprocessError, RuntimeError):
                result["error"] = "播报未完成，请确认音箱在线、未播放且未通话。"
    except RuntimeError as e:
        if "退出码 255" in str(e):
            result = {
                "error": "没能通过 SSH 连接 小爱音箱。请确认小爱已通电、主机在家庭网络内，且 SSH 密钥与音箱匹配。"
            }
        else:
            result = {"error": str(e)}
    except ValueError as e:
        result = {"error": str(e)}
    except (OSError, subprocess.SubprocessError, ImportError):
        result = {"error": "连接或本地组件不可用，请检查 Wi-Fi 和助手目录。"}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
