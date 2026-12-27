"""Read-only LX06 projections. Only aggregate and validate on the speaker.
Never expose system commands, alarm labels, tracks, network IDs or file names as arguments.
"""

import re

import native


def bounded_numbers(raw, count):
    fields = raw.split()
    if len(fields) != count or not all(re.fullmatch(r"[0-9]{1,12}", n) for n in fields):
        raise ValueError
    return [int(x) for x in fields]


def health(raw):
    total, avail, storage, free, uptime = bounded_numbers(raw, 5)
    if not (0 < avail <= total < 1024 * 1024 and 0 <= free <= storage < 2**29):
        raise ValueError
    elapsed = (
        f"{uptime // 86400}天{uptime % 86400 // 3600}小时"
        if uptime >= 86400
        else (f"{uptime // 3600}小时" if uptime >= 3600 else f"{uptime // 60}分钟")
    )
    return f"音箱已运行{elapsed}。内存还可用{avail / 1024:.1f}兆，共{total / 1024:.0f}兆。数据分区还剩{free / 1024:.1f}兆，共{storage / 1024:.1f}兆。"


def cpu(raw):
    t1, i1, t2, i2 = bounded_numbers(raw, 4)
    if not (t2 > t1 >= i1 and 0 <= i2 - i1 <= t2 - t1):
        raise ValueError
    percent = round(100 * (1 - (i2 - i1) / (t2 - t1)))
    return f"刚才这一小段，音箱整体处理器占用约百分之{percent}。"


def alarm_total(raw):
    (n,) = bounded_numbers(raw, 1)
    if n > 999:
        raise ValueError
    if n == 0:
        return "小爱现在没有返回已存的闹钟。"
    return f"小爱列出了{n}个闹钟，包括可能已停用的。"


def child(raw):
    return {"true": "儿童模式已开启。", "false": "儿童模式已关闭。"}[raw]


def alarm_volume(raw):
    (n,) = bounded_numbers(raw, 1)
    if n > 100:
        raise ValueError
    return f"小爱返回的闹钟音量值是{n}，实际响铃音量还没验证。"


def casting(raw):
    (n,) = bounded_numbers(raw, 1)
    if n == 0:
        return "音箱没有检测到正在进行的投放。"
    if n <= 3:
        return "投放通道正在使用，不能确定有没有声音。"
    raise ValueError


def wireless(raw):
    fields = raw.split()
    if len(fields) != 2 or not all(re.fullmatch(r"-?[0-9]{1,4}", v) for v in fields):
        raise ValueError
    f, db = map(int, fields)
    if not -126 <= db <= -1:
        raise ValueError
    if 2412 <= f <= 2484:
        band = "2.4"
    elif 5000 <= f < 5925:
        band = "5"
    else:
        raise ValueError
    return f"音箱现在连的是{band}吉赫兹无线网络，信号强度是负{-db}分贝毫瓦。"


def bluetooth(raw):
    return {"false": "音箱蓝牙开关目前关闭。", "true": "音箱蓝牙开关目前开启。"}[raw]


def mesh(raw):
    enabled, running = raw.split()
    if enabled not in ("true", "false") or running not in ("true", "false"):
        raise ValueError
    if enabled == "false" and running == "false":
        return "音箱的蓝牙网关已关闭。"
    if enabled == "true" and running == "true":
        return "音箱的蓝牙网关已开启，组网服务正在运行。"
    return "蓝牙网关的开关设置和运行状态不一致。"


VOICES = {"AiNiRobot": "蜜糖", "XiaoMi": "茉莉", "XiaoMi_M88": "青葱"}
LANGUAGES = {"cmn-Hans-CN": "普通话", "yue-Hans-cant1236": "粤语"}


def tone(raw):
    voice, lang, *available = raw.split()
    if not available or voice not in available or len(available) != len(set(available)):
        raise ValueError
    current = f"小爱现在用{LANGUAGES[lang]}，音色是{VOICES[voice]}。"
    others = [VOICES[k] for k in available if k != voice]
    return current + ("另外还列出了" + "和".join(others) + "。" if others else "")


QUERIES = {
    "wireless": (
        r"""
iw dev wlan0 link |awk '$1=="freq:" { f=$2 } $1=="signal:" && $3=="dBm" { db=$2 } END { if(f>0 && db<0)print f,db }'
""",
        wireless,
    ),
    "bluetooth": (
        r"""
ubus -t 2 call mibt status |jsonfilter -e '@.info'|jsonfilter -e '@.enable' |grep -Ex 'true|false'
""",
        bluetooth,
    ),
    "mesh": (
        r"""
ubus -t 2 call mibt_mesh mesh_status|jsonfilter -e '@.info'|jsonfilter -e '@.mesh_is_enable' -e '@.mesh_is_running'
""",
        mesh,
    ),
    "voice": (
        r"""
ubus -t 2 call mibrain tts_vendor_show|jsonfilter -e '@.info'|jsonfilter -e '@.vendor[@.selected=true].name' -e '@.language[@.selected=true].name' -e '@.vendor[*].name'
""",
        tone,
    ),
    "health": (
        r"""
awk '/^MemTotal:/{t=$2}/^MemAvailable:/{a=$2} END{print t,a}' /proc/meminfo
df -k /data | awk '$NF=="/data"{print $2,$4}'
cut -d. -f1 /proc/uptime
""",
        health,
    ),
    "cpu": (
        r"""
sample() { awk '/^cpu / {print $2+$3+$4+$5+$6+$7+$8+$9,$5+$6}' /proc/stat; }
sample; sleep 0.4;sample
""",
        cpu,
    ),
    "alarm_count": (
        r"""
result=$(ubus -t 2 call alarm alarm_query '{"type":"ALARM"}')
test "$(printf '%s\n' "$result"|jsonfilter -e '@.code')" = 0
data=$(printf '%s\n' "$result" |jsonfilter -e '@.info')
alarms=$(printf '%s\n' "$data"|jsonfilter -e '@.alarm')
case "$alarms" in
  \[*\]) ;;
  *) exit 22;;
esac
if printf '%s\n' "$alarms" |grep -Eq '^\[[[:space:]]*\]$';then echo 0;else
  n=$(printf '%s\n' "$data" |jsonfilter -e '@.alarm[*]'|wc -l)
  test "$n" -ge 1 && echo "$n"
fi
""",
        alarm_total,
    ),
    "alarm_volume": (
        r"""
result=$(ubus -t 2 call alarm alarm_get_volume)
test "$(echo "$result"|jsonfilter -e '@.code')" = 0
echo "$result"|jsonfilter -e '@.info'|jsonfilter -e '@.volume'
""",
        alarm_volume,
    ),
    "child_mode": (
        r"""
result=$(ubus -t 2 call path_child_mode status)
test "$(echo "$result"|jsonfilter -e '@.code')" = 0
echo "$result"|jsonfilter -e '@.info'|jsonfilter -e '@.isChildMode'
""",
        child,
    ),
    "casting": (
        r"""
ubus -t 2 call mediaplayer player_get_context |jsonfilter -e '@.info'|jsonfilter -e '@.mdplay_status'
""",
        casting,
    ),
}


def read(field):
    if field not in QUERIES:
        raise ValueError
    command, render = QUERIES[field]
    raw = native.audio.remote(native.GUARD + command).decode().strip()
    try:
        return render(raw)
    except (ValueError, KeyError) as exc:
        raise ValueError("原厂读数异常") from exc
