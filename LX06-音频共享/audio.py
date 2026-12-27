"""LX06 1.94.41: reversible ALSA sharing. No sound data leaves the device."""
import hashlib
import os
import ipaddress
import array
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import wave

BASE = Path(__file__).resolve().parent
SSH = ["ssh", "-F", "/dev/null", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
       "-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey",
       "-o", "HostKeyAlgorithms=+ssh-rsa", "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
       "-o", f"UserKnownHostsFile={Path.home()}/.ssh/lx06_host_known_hosts",
       "-o", "StrictHostKeyChecking=yes", "-i", str(Path.home()/".ssh/lx06_host"),
       "root@" + str(ipaddress.IPv4Address(os.getenv("LX06_SPEAKER_IP","192.0.2.1")))]
ROOT = "/tmp/lx06-audio-share"
SOURCE = {
    "/etc/asound.conf": "96cdc075b1d372353fe5ea9c0ee66321cb2fa4f36eb42c1ca65b68ff886db705",
    "/etc/asound.conf.dts": "9ffbd6c3107dc05ffbae4c3787877d17c1a2ec8a3ca9ccbc9bb78bcbe44e03db",
    "/usr/lib/libxaudio_engine.so": "ae3f7ca5502f74eb88d2001253cb0c3cd4fdb9d6e860c902b44964f0aa2dc65c",
}

# Open-XiaoAI bc3396c64e2a435f354eb5cb12a203981f1fe422, LX06 audio settings.
# Use a separate, owner-only IPC key. Leave all playback definitions intact.
CAPTURE = b"""pcm.mico_record {
    type plug
    slave.pcm Capture
}
pcm.noop {
    type plug
    slave.pcm Capture
}
pcm.Capture {
    type plug
    slave.pcm {
        type dsnoop
        ipc_key 1060941
        ipc_perm 0600
        slave {
            pcm "hw:0,3"
            rate 48000
            format S32_LE
            channels 8
            period_size 384
            buffer_size 6144
        }
    }
}

"""

def remote(cmd, payload=b""):
    result = subprocess.run(SSH+[cmd], input=payload, stdout=subprocess.PIPE, timeout=55)
    if result.returncode:
        print(result.stdout.decode(errors="replace")[:800],file=sys.stderr)
        raise RuntimeError(f"音箱操作未完成，退出码 {result.returncode}。请先检查连接和音频状态。")
    return result.stdout

def build():
    staged = {}
    for path, expected in SOURCE.items():
        original = remote("cat "+path)
        if hashlib.sha256(original).hexdigest() != expected:
            raise RuntimeError(f"文件不匹配，停止操作 {path}")
        if path.endswith(".so"):
            old = b"hw:0,3\x00"
            if original.count(old) != 1:
                raise RuntimeError("音频设备名称不唯一")
            patched = original.replace(old, b"noop\x00\x00\x00")
            if len(patched) != len(original):
                raise RuntimeError("音频引擎长度异常")
        else:
            start = original.index(b"pcm.mico_record {")
            end = original.index(b"defaults.pcm.rate_converter", start)
            patched = original[:start]+CAPTURE+original[end:]
        staged[Path(path).name] = patched
    staged["checksums"] = "".join(
        f"{hashlib.sha256(value).hexdigest()}  {key}\n" for key,value in staged.items()
    ).encode()
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, blob in staged.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(blob)
            entry.mode = 0o600
            tar.addfile(entry, io.BytesIO(blob))
    return data.getvalue()

WAKE_GUARD=r"""
# The firmware emits SpeechWakeup.Wakeup before it returns recognized text.
# Compare the first event in RAM. Never export it or stop other players.
eventlog=/tmp/mico_aivs_lab/event.log
first_event() {
    latest=
    if [ -r "$eventlog" ]; then IFS= read -r latest < "$eventlog" || latest=; fi
}
first_event
start_event="$latest"
new_wake() {
    first_event
    case "$latest" in
      *SpeechWakeup*) test -n "$start_event" && test "$start_event" != "$latest";;
      *) return 1;;
    esac
}
"""
GUARDED_PLAYER=r"""
if new_wake; then exit 48;fi
player_bin=$(command -v miplayer)
"$player_bin" -f "$f" </dev/null >/dev/null 2>&1 &
child=$!
cancel_child() {
    if [ "/proc/$child/exe" -ef "$player_bin" ];then
        kill -TERM "$child" 2>/dev/null || :
        sleep 0.12
        if [ "/proc/$child/exe" -ef "$player_bin" ];then kill -KILL "$child" 2>/dev/null || :;fi
    fi
    wait "$child" 2>/dev/null || :
    exit 48
}
trap 'cancel_child' HUP INT TERM
n=0
while kill -0 "$child" 2>/dev/null;do
    if new_wake || [ -f /tmp/mipns/mute ] || [ "$n" -ge 310 ];then cancel_child;fi
    sleep 0.12
    n=$((n+1))
done
trap 'exit 1' HUP INT TERM
wait "$child"
if new_wake; then exit 48;fi
"""

def speech_job(text, silent=False, interruptible=False):
    """Use Xiaomi's own speech synthesis. No text interpolated into a shell."""
    import json
    text = text.strip()
    if not text or len(text) > 320:
        raise ValueError("请输入 1 至 320 字的普通文本。")
    request = json.dumps(dict(text=text, save=1, play=0), ensure_ascii=False)
    op = r"""
set -eu
IFS= read -r request
test "$(/usr/bin/voip_helper -e query)" = idle
case "$(ubus -t 2 call mediaplayer player_get_play_status | jsonfilter -e '@.info' | jsonfilter -e '@.status')" in 0|2|3) :;; *) exit 45;; esac
result=$(ubus -t 12 call mibrain text_to_speech "$request")
test "$(echo "$result" | jsonfilter -e '@.code')" = 0
f=$(printf '%s\n' "$result" | jsonfilter -e '@.info' | jsonfilter -e '@.path')
printf '%s\n' "$f" | grep -Eq '^/tmp/tts/tts_[[:alnum:]_]+\.mp3$'
test -s "$f" && test ! -L "$f" || exit 1
trap 'rm "$f"' EXIT
trap 'exit 1' HUP INT TERM
wc -c < "$f"
"""
    if not silent:
        op += r"""
test "$(/usr/bin/voip_helper -e query)" = idle
case "$(ubus -t 2 call mediaplayer player_get_play_status | jsonfilter -e '@.info' | jsonfilter -e '@.status')" in 0|2|3) :;; *) exit 45;; esac
"""
        if interruptible:
            op=WAKE_GUARD+op+GUARDED_PLAYER
        else:
            op+='timeout -t 39 -s KILL miplayer -f "$f" >/dev/null 2>&1\n'
    return op,(request+"\n").encode()

def speak(text,silent=False,interruptible=False):
    size = int(remote(*speech_job(text,silent,interruptible)).strip())
    if size <= 0: raise RuntimeError("未取得有效的小爱语音。")
    print(f"小爱原生合成完成，{size} 字节。"+("未播放。" if silent else "已提交播放。"))

def main(action):
    ops = (BASE/"device.sh").read_text()
    if action in ("say", "silent"):
        speak("音频通道测试。" if action == "silent" else input("请输入要在小爱音箱上播报的文字，回车播放。\n"), action == "silent")
        return
    if action == "apply":
        if remote("if test -e /tmp/lx06-audio-share; then echo present; fi").strip():
            print("检测到临时目录，未重复安装。")
            print(remote(ops+"\nstatus_audio\n").decode(),end="")
            return
        blob = build()
        print(remote(ops+"\napply_audio\n", blob).decode(),end="")
    elif action in ("check", "restore", "status"):
        print(remote(ops+"\n"+action+"_audio\n").decode(),end="")
    else:
        raise SystemExit("audio.py apply | check | restore | status | say | silent")

if __name__ == "__main__":
    try:
        main(sys.argv[1] if len(sys.argv)==2 else "status")
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc))
