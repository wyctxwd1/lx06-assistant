set -eu
umask 077
d=/tmp/lx06-audio-share
paths="/etc/asound.conf /etc/asound.conf.dts /usr/lib/libxaudio_engine.so"
[ "$(micocfg_model)" = LX06 ]
grep -q "ROM '1.94.41'" /usr/share/mico/version
audio_ready() {
    p=$(pidof mipns-xiaomi) || return 1
    test -n "$p" && grep -q 'RUNNING' /proc/asound/card0/pcm3c/sub0/status &&
        grep -q "owner_pid *: $p$" /proc/asound/card0/pcm3c/sub0/status &&
        pidof mibrain_service >/dev/null
}
wait_audio() {
    n=0
    until audio_ready; do
        n=$((n+1))
        if [ "$n" -ge 12 ]; then echo '语音服务未就绪' >&2;return 1;fi
        sleep 1
    done
}
status_audio() {
    attached=0
    for f in $paths; do
        if [ "$f" -ef "$d/$(basename "$f")" ];then attached=$((attached+1));fi
    done
    case "$attached" in
        0) echo "当前使用原厂音频配置。";;
        3) echo "临时共享音频配置已挂载，断电后自动撤销。";;
        *) echo "临时配置不完整，请恢复原厂音频。";;
    esac
    echo "PNS $(pidof mipns-xiaomi)  mibrain $(pidof mibrain_service)  microphone $(/etc/init.d/pns mic_get)"
    head -2 /proc/asound/card0/pcm3c/sub0/status
    cat /proc/asound/card0/pcm3c/sub0/hw_params
    grep MemAvailable /proc/meminfo
}
idle_for_audio() {
    test ! -f /tmp/mipns/mute
    context=$(ubus -t 2 call mediaplayer player_get_context | jsonfilter -e '@.info')
    test "$(printf '%s\n' "$context" | jsonfilter -e '@.is_alarm')" = 0
    test "$(printf '%s\n' "$context" | jsonfilter -e '@.mdplay_status')" = 0
    case "$(printf '%s\n' "$context" | jsonfilter -e '@.status')" in 0|2|3) :;; *) exit 45;; esac
}
check_audio() {
    for f in $paths;do test "$f" -ef "$d/$(basename "$f")";done
    audio_ready
    before=$(pidof mipns-xiaomi)
    test "$(/etc/init.d/pns mic_get)" = on
    test "$(/usr/bin/voip_helper -e query)" = idle
    idle_for_audio
    # No audio files or network audio. Discard the PCM inside the speaker.
    count=$(timeout -t 5 -s KILL arecord -q -t raw -D noop -f S16_LE -r 16000 -c 1 --buffer-size 480 --period-size 160 -d 2 | wc -c)
    echo "PCM bytes $count / 64000"
    test "$count" -eq 64000
    sleep 1
    audio_ready
    test "$before" = "$(pidof mipns-xiaomi)"
    echo "共享接口自检通过，测试数据已在音箱上丢弃。"
    status_audio
}
restore_audio() {
    if [ ! -d "$d" ];then status_audio;return;fi
    cd /
    restart_needed=0
    # The running speech process keeps the library mapped. Release it first.
    if [ /usr/lib/libxaudio_engine.so -ef "$d/libxaudio_engine.so" ]; then
        trap - EXIT
        trap '/etc/init.d/pns start; exit 1' HUP INT TERM
        /etc/init.d/pns stop
        restart_needed=1
        n=0
        while pidof mipns-xiaomi >/dev/null && [ "$n" -lt 8 ]; do
            sleep 1
            n=$((n+1))
        done
    fi
    failed=0
    for f in $paths;do
        if [ "$f" -ef "$d/$(basename "$f")" ];then
            umount "$f" || failed=1
        fi
    done
    if [ "$restart_needed" = 1 ];then
        /etc/init.d/pns start
        trap - HUP INT TERM
    fi
    [ "$failed" = 0 ] || return 1
    for f in checksums asound.conf asound.conf.dts libxaudio_engine.so;do
        if [ -f "$d/$f" ]; then rm "$d/$f";fi
    done
    rmdir "$d"
    wait_audio
    echo "Original audio restored"
}
apply_audio() {
    audio_ready
    test "$(/etc/init.d/pns mic_get)" = on
    test "$(/usr/bin/voip_helper -e query)" = idle
    idle_for_audio
    test "$(awk '/MemAvailable:/{print $2}' /proc/meminfo)" -gt 24576
    if [ -e "$d" ]; then echo '音频目录已存在，先检查状态' >&2;exit 1;fi
    if grep -Eq ' (/etc/asound.conf(.dts)?|/usr/lib/libxaudio_engine.so) ' /proc/mounts;then exit 1;fi
    mkdir -m 700 "$d"
    trap 'restore_audio >&2' EXIT
    trap 'exit 1' HUP INT TERM
    cd "$d"
    tar -xf -
    sha256sum -c checksums
    for f in $paths;do mount --bind "$d/$(basename "$f")" "$f";done
    /etc/init.d/pns restart
    sleep 2
    wait_audio
    check_audio
    trap - EXIT HUP INT TERM
}
