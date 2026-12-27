"""Typed LX06 tools. Only the foreground UI can approve and submit an action."""

import subprocess
import sys
import re
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "LX06-音频共享"))
import audio

COMMANDS = {
    "tv_on": "打开电视",
    "tv_off": "关闭电视",
    "ac_on": "打开空调",
    "ac_off": "关闭空调",
    "living_light_on": "打开客厅灯",
    "living_light_off": "关闭客厅灯",
}
GUARD = """
set -eu
test "$(micocfg_model)" = LX06
test "$(voip_helper -e query)" = idle
"""


def clock_reading():
    # Reading the device clock must not generate another recognition event.
    now = audio.remote(GUARD + "date '+%H:%M'\n").decode().strip()
    if not re.fullmatch(r"\d\d:\d\d", now):
        raise ValueError("音箱时间异常")
    return now


def night_mode(value):
    labels = {"night": "夜间", "day": "白天", "normal": "普通"}
    total, light, volume = value.split()
    if total == light == volume:
        return "音箱、灯光和音量均处于" + labels[total] + "模式。"
    return f"音箱处于{labels[total]}模式，灯光和音量分别采用{labels[light]}、{labels[volume]}设置。"


def playback(value):
    playing, alarm = value.split()
    if alarm == "1":
        return "音箱正在响铃。"
    if alarm != "0":
        raise ValueError("未知的响铃状态")
    return {"0": "播放器当前空闲。", "1": "播放器正在播放。", "2": "播放已暂停。", "3": "播放已停止。"}[
        playing
    ]


def readiness(value):
    names = ("原生语音", "小爱指令", "红外", "米家通信", "闹钟")
    if not re.fullmatch("[01]{5}", value):
        raise ValueError("不完整的服务状态")
    absent = [n for n, b in zip(names, value) if b == "0"]
    if len(absent) == len(names):
        return "未检测到原生语音、小爱指令、红外、米家通信和闹钟进程。"
    if absent:
        return "未检测到" + "、".join(absent) + "进程，其他进程在运行。"
    return "原生语音、小爱指令、红外、米家通信和闹钟进程都在运行。尚未测试家电响应。"


def frontend(value):
    if not re.fullmatch("[01]{4}", value):
        raise ValueError("不完整的音频状态")
    names = ("回声消除", "声源定位", "人声检测", "唤醒")
    seen = [n for n, b in zip(names, value) if b == "1"]
    return "检测到" + "、".join(seen) + "线程在运行。" if seen else "未检测到语音处理线程。"


def firmware(value):
    if not re.fullmatch(r"\d{1,3}\.\d{1,3}\.\d{1,3}", value):
        raise ValueError("版本格式异常")
    return "音箱是小爱音箱 Pro，型号 LX06，固件版本 " + value + "。"


# Fixed commands only. Reduce responses to public status fields on the
# speaker; never return media titles, schedules, network IDs or transcripts.
READERS = {
    "night_mode": (
        r"""
ubus -t 2 call nightmode current | jsonfilter -e '@.total' -e '@.light' -e '@.volume'
""",
        night_mode,
    ),
    "hourly_chime": (
        r"""
ubus -t 2 call alarm chime_hourly_get | jsonfilter -e '@.info' | jsonfilter -e '@.status'
""",
        lambda v: {"ON": "整点报时已开启。", "OFF": "整点报时已关闭。"}[v],
    ),
    "playback": (
        r"""
ubus -t 2 call mediaplayer player_get_context | jsonfilter -e '@.info' | jsonfilter -e '@.status' -e '@.is_alarm'
""",
        playback,
    ),
    "services": (
        r"""
for name in mipns-xiaomi mibrain_service mico_ir_agent miio_client alarmd; do
    if pidof "$name" >/dev/null; then printf 1; else printf 0; fi
done
""",
        readiness,
    ),
    "audio_frontend": (
        r"""
p=$(pidof mipns-xiaomi)
test -n "$p"
threads=$(cat /proc/"$p"/task/*/comm)
for name in aec doa vad wakeup; do
    if printf '%s\n' "$threads" | grep -qx "$name"; then printf 1; else printf 0; fi
done
""",
        frontend,
    ),
    "firmware": ("uci -c /usr/share/mico get version.version.ROM\n", firmware),
}


def read(action):
    if action in READERS:
        command, render = READERS[action]
        value = audio.remote(GUARD + command).decode().strip()
        try:
            return render(value)
        except (KeyError, ValueError):
            raise ValueError("设备没有返回可验证的状态。") from None
    if action not in {"clock", "volume", "status", "overview"}:
        raise ValueError("超出只读工具范围")
    parts = []
    if action in {"clock", "overview"}:
        clock = clock_reading()
        parts.append("音箱时间" + clock)
    if action in {"volume", "status", "overview"}:
        out = (
            audio.remote(
                GUARD
                + r"""
ubus call mediaplayer player_get_play_status | jsonfilter -e '@.info' | jsonfilter -e '@.volume'
awk '/^MemAvailable:/{print $2}' /proc/meminfo
/etc/init.d/pns mic_get
if grep -q '/lx06-audio-share/libxaudio_engine.so ' /proc/self/mountinfo; then echo yes; else echo no;fi
"""
            )
            .decode()
            .strip()
            .split()
        )
        v, mem, mic, shared = out
        if not 0 <= int(v) <= 100 or not 0 <= int(mem) < 1000000 or mic not in ("on", "off"):
            raise ValueError("异常状态")
        if action in {"volume", "overview"}:
            parts.append(f"音量{int(v)}%")
        if action in {"status", "overview"}:
            parts.extend(
                [
                    "可用内存%.1f MiB" % (int(mem) / 1024),
                    "麦克风" + ("开启" if mic == "on" else "静音"),
                    "音频共享" + ("开启" if shared == "yes" else "关闭"),
                ]
            )
    return "，".join(parts) + "。"


def approve(label):
    script = """on run argv
set resultDialog to display dialog ("要在家里执行这项操作吗？" & return & item 1 of argv) buttons {"取消", "确认执行"} default button "取消" cancel button "取消" giving up after 18
if gave up of resultDialog then return "no"
if button returned of resultDialog is "确认执行" then return "yes"
return "no"
end run"""
    ok = subprocess.run(
        ["/usr/bin/osascript", "-", label], input=script.encode(), capture_output=True, timeout=22
    )
    return not ok.returncode and ok.stdout.strip() == b"yes"


if __name__ == "__main__":
    print(read(sys.argv[1]))
