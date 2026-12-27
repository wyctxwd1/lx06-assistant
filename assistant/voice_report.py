"""Display the current voice session's counters. Never read the chat socket."""

import json
import os
import stat
import tempfile
import time
from pathlib import Path

from agent_tools import TOOLS

LABELS = {
    "action_expired": "会话校验失效，未提交",
    "receipt_unbound": "原厂受理，后续凭据未更新",
    "receipt_bound": "原厂受理，同轮校验已衔接",
    "receipt_unknown": "未取得原厂回执",
    "watch_ready": "已就绪",
    "watch_new": "新唤醒",
    "watch_ai": "进入助手",
    "watch_stop": "请求原生播报让出音箱",
    "watch_native": "原生处理",
    "watch_cancel": "结束话题",
    "watch_refused": "操作未获准",
    "watch_granted": "操作已获准",
    "begin": "处理首句",
    "admit_ready": "双向通道已连接",
    "admit_gate_busy": "通道暂时被占用",
    "admit_busy": "音箱忙",
    "admit_muted": "实体静音",
    "admit_call": "通话中",
    "admit_expired": "本次唤醒过期",
    "admit_unmounted": "共享未挂载",
    "admit_closed": "连接已关闭",
    "admit_disconnected": "连接失败",
    "admit_not_ready": "音频服务未就绪",
    "admission_retry": "重新检查音箱占用",
    "player_ready": "播放器空闲",
    "player_recovered": "原生播报已让出音箱",
    "player_busy": "播放器仍被占用",
    "player_native": "交由原生处理",
    "player_call": "通话中",
    "player_media": "其他媒体占用",
    "player_alarm": "闹钟响铃",
    "player_muted": "麦克风已静音",
    "player_changed": "已经换到新唤醒",
    "model": "模型响应",
    "playing": "开始播报",
    "audio_started": "收到首帧音频",
    "speech_start": "检测到人声",
    "speech_end": "检测到句尾",
    "hold": "暂停当前播报",
    "speech_discard": "过滤短暂声音",
    "release": "恢复播报",
    "echo_filtered": "过滤回声",
    "backchannel": "简短附和",
    "recognized": "收到转写结果",
    "power_compare": "米家开关状态比对",
    "cut": "旧播报终止",
    "replaced": "切换回答",
    "listening_story": "等待分段讲完",
    "unclear_interruption": "插话未听清，本轮不再提交新操作",
    "waiting_silent": "保留原位，静默等候",
    "resumed": "继续原回答",
    "done": "播报结束",
    "link_busy": "音箱被占用",
    "link_closed": "连接关闭",
    "link_wake": "被下一次唤醒打断",
    "link_play_error": "播报失败",
    "link_tts_error": "语音合成失败",
    "link_expired": "本轮过期",
    "speech_timeout": "说话超时",
    "reply_timeout": "回复超时",
    "audio_timeout": "收音超时",
    "wait_end": "续听结束",
    "end": "会话结束",
    "cancelled": "已取消",
    "tool": "工具请求",
    "result": "工具反馈",
    "web_result": "网页查证",
    "device": "设备指令",
    "prepare": "已申请静默合成首段",
    "asr_pressure": "转写排队已达到上限，停止收音",
    "ds_asr": "DeepSeek 转写",
    "opening_queued": "静默准备第一句",
    "opening_ready": "首句校验完成，衔接后文",
    "ds_tts": "DeepSeek 合成结束",
    "ds_audio": "DeepSeek 首批音频",
    "media_drained": "播放前收音交接",
    "mijia": "米家直连回执",
    "early_input": "已能边处理边听",
    "resumed_at_end": "原播报已结束，接着听",
    "superseded": "新插话接替待处理计划",
    "part": "完整播出一段",
    "synthesis": "送出文本至播放器开始",
    "reply_time": "识别起点至播放器开始",
    "proposal_blocked": "计划未通过校验",
}


def current():
    choices = []
    for d in Path(tempfile.gettempdir()).glob("lx06-session-*"):
        try:
            s = d.lstat()
            if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
                continue
            if not (d / "chat.sock").is_socket():
                continue
            p = d / "events.jsonl"
            f = p.lstat()
            if stat.S_ISREG(f.st_mode) and f.st_uid == os.getuid() and not f.st_mode & 0o077:
                choices.append((f.st_mtime_ns, p))
        except OSError:
            continue
    if not choices:
        return []
    result = []
    with os.fdopen(os.open(max(choices)[1], os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
        for row in stream.read(70000).splitlines():
            try:
                v = json.loads(row)
            except (ValueError, UnicodeError):
                continue
            if isinstance(v, dict) and type(v.get("t")) is int and type(v.get("event")) is str:
                result.append(v)
    return result


def recent_summary(events):
    """Describe observed transitions in a bounded tail. Never infer human intent."""
    names = [e.get("event") for e in events]
    out = []
    if "hold" in names:
        idx = len(names) - 1 - names[::-1].index("hold")
        pid = events[idx].get("pid")
        later = [r for r in events[idx + 1 :] if r.get("pid") == pid]
        reason = "检测到声音，暂时还没有后续结果。"
        replaced = False
        for r in later:
            kind = r.get("event")
            if kind == "replaced":
                replaced = True
                reason = "原回答已停止，还没有看到新回答开始播放。"
            elif kind == "playing" and replaced:
                reason = "已切换到新回答，播放器已启动。"
                break
            elif kind == "waiting_silent":
                reason = "原回答已暂停，正在等对方开口。"
            elif kind in ("resumed", "release", "resumed_at_end"):
                reason = (
                    "原段已经结束，继续等你说话。"
                    if kind == "resumed_at_end"
                    else "已发送原位续播请求。"
                )
                break
            elif kind in ("end", "cancelled", "link_closed", "link_wake"):
                reason = "原来的这轮已结束或取消。"
                break
            elif kind in ("speech_discard", "backchannel", "echo_filtered"):
                label = {
                    "speech_discard": "声音太短，没送去转写",
                    "backchannel": "识别为简短附和",
                    "echo_filtered": "识别为回声",
                }[kind]
                reason = label + (
                    "，已发出续播请求。" if any(x.get("event") == "release" for x in later) else "。"
                )
                break
            elif kind in (
                "link_play_error",
                "link_tts_error",
                "reply_timeout",
                "audio_timeout",
                "speech_timeout",
                "asr_pressure",
            ) or (kind == "ds_asr" and r.get("ok") is False):
                reason = ("转写失败" if kind == "ds_asr" else LABELS[kind]) + "。"
                break
        out.append("上次暂停  " + reason)
    out.append(
        f"暂停 {names.count('hold')} 次，过滤短声 {names.count('speech_discard')} 次，切换回答 {names.count('replaced')} 次，原位续讲 {names.count('resumed')} 次。"
    )
    replies = [e for e in events if e.get("event") == "device"]
    if replies:
        confirmed = sum(e.get("verified") is True for e in replies)
        received = sum(e.get("ok") is True and e.get("verified") is not True for e in replies)
        out.append(
            f"设备结果  有状态回读 {confirmed} 次，仅受理 {received} 次，无可靠回执 {len(replies) - confirmed - received} 次。"
        )
    times = []
    for name, label in (
        ("reply_time", "到播放器启动"),
        ("ds_asr", "转写"),
        ("model", "规划"),
        ("ds_audio", "合成首包"),
    ):
        vals = sorted(
            e["ms"]
            for e in events
            if e.get("event") == name and type(e.get("ms")) is int and 0 <= e["ms"] <= 180000
        )
        if vals:
            m = len(vals) // 2
            times.append(f"{label} {(vals[m] + vals[~m]) / 2000:.2f} 秒（{len(vals)} 次）")
    if times:
        out.append("分项中位耗时  " + "，".join(times) + "。")
    return out


def report(rows):
    if not rows:
        return "还没有可读的语音事件。请在语音开启期间查看，正常停止后会清除。"
    out = ["当前保留的语音事件（本地临时数据）", *recent_summary(rows), "", "最近事件", ""]
    for r in rows[-100:]:
        name = r["event"]
        if name not in LABELS or not 0 < r["t"] < 4102444800:
            continue
        when = time.strftime("%H:%M:%S", time.localtime(r["t"]))
        if type(r.get("ts_ms")) is int:
            when += f".{r['ts_ms'] % 1000:03d}"
        extras = []
        if type(r.get("tool")) is str and r["tool"] in TOOLS:
            extras.append(r["tool"])
        if type(r.get("ms")) is int:
            extras.append(f"{r['ms']} 毫秒")
        if name == "power_compare":
            extras.append(
                "已符合目标，不用动作"
                if r.get("verified")
                else ("需要操作" if r.get("ok") else "未取得读数")
            )
        if name == "end" and type(r.get("frames")) is int:
            extras.append(f"收音 {r['frames'] * 0.02:.1f} 秒")
            if type(r.get("rss_kb")) is int:
                extras.append(f"会话主进程峰值 {r['rss_kb'] / 1024:.0f} MiB")
        if (
            name in ("recognized", "result", "device", "web_result", "mijia", "ds_asr", "ds_tts")
            and r.get("ok") is False
        ):
            extras.append("未成功")
        if name in ("mijia", "device") and r.get("ok") is True:
            extras.append("有读回状态" if r.get("verified") else "只收到受理回执")
        out.append("  ".join([when.ljust(12), LABELS[name]] + extras))
    out += [
        "",
        "“暂停当前播报”代表发送了暂停请求。“切换回答”后再次看到“开始播报”，才表明新一轮已开始播放。",
        "首句从语音主机收到识别结果开始计时。后续从判断句尾开始计时，包括转写。开始播放指播放器启动。",
        "设备回报状态也可能滞后。本报告不展示对话原文。",
    ]
    return "\n".join(out)


if __name__ == "__main__":
    try:
        print(report(current()))
    except OSError:
        print("当前语音会话已关闭。")
