"""One handoff per native wake. Never pause unrelated media or replay an action."""

import os
import re
import time

import assistant
from diagnostics import trace

# Late streaming replies can start AFTER a few idle player readings. Watch
# for a matching synthesizer event first. Never use wall-clock delay alone
# as evidence that a playing item belongs to us.
CHECK = r"""
set -eu
IFS= read -r expected
IFS= read -r prior
IFS= read -r paused
log=/tmp/mico_aivs_lab/instruction.log
dialog() { grep 'RecognizeResult' "$log"|tail -n 1|jsonfilter -e '@.header.dialog_id' 2>/dev/null || :; }
wake() { grep 'SpeechWakeup' /tmp/mico_aivs_lab/event.log|grep '"Wakeup"'|tail -n 1|jsonfilter -e '@.header.id' 2>/dev/null || :; }
wake_id=$(wake)
done_with() { printf '%s %s\n' "$1" "$wake_id"; exit 0; }
same() {
    test -n "$expected" && test "$(dialog)" = "$expected" &&
    test -n "$wake_id" && test "$(wake)" = "$wake_id"
}
observe() {
    same || done_with changed
    test ! -f /tmp/mipns/mute || done_with muted
    test "$(/usr/bin/voip_helper -e query)" = idle || done_with call
    matched=$(grep -F "$expected" "$log" || :)
    if printf '%s\n' "$matched"|grep -Eq '"(AudioPlayer|PlaybackController|MiotController|DeviceControl|Alerts|Phone|Speaker|Application|TVController)"'; then done_with native; fi
    speech=0
    if printf '%s\n' "$matched"|grep 'SpeechSynthesizer'|grep -q '"Speak"';then speech=1;fi
    info=$(ubus -t 2 call mediaplayer player_get_context | jsonfilter -e '@.info')
    test "$(printf '%s\n' "$info"|jsonfilter -e '@.is_alarm')" = 0 || done_with alarm
    test "$(printf '%s\n' "$info"|jsonfilter -e '@.mdplay_status')" = 0 || done_with media
    player=$(printf '%s\n' "$info"|jsonfilter -e '@.status')
}
if [ -n "$prior" ] && [ "$wake_id" != "$prior" ];then done_with changed;fi
n=0
quiet=0
while [ "$n" -lt 30 ]; do
    observe
    case "$player" in
    0|2|3)
        if [ "$speech" = 1 ] || [ "$n" -ge 10 ];then quiet=$((quiet+1));else quiet=0;fi
        if [ "$quiet" -ge 3 ];then
            same || done_with changed
            if [ "$paused" = 1 ]; then done_with recovered;else done_with ready;fi
        fi
        ;;
    1)
        quiet=0
        if [ "$n" -ge 8 ] && [ "$paused" = 0 ] && [ "$speech" = 1 ];then
            observe
            if [ "$speech" = 1 ] && [ "$player" = 1 ] &&
               ! pidof arecord >/dev/null && ! pidof miplayer >/dev/null &&
               same && test ! -f /tmp/mipns/mute;then
                paused=1
                ubus -t 2 call mediaplayer player_play_operation '{"action":"pause","media":"common"}' >/dev/null || :
            fi
        fi
        ;;
    *) done_with busy;;
    esac
    n=$((n+1))
    sleep 0.20
done
done_with busy
"""


class PlayerGate:
    """Bounded, wake-scoped check shared by the first attempt and a busy retry."""

    def __init__(self):
        self.wake = ""
        self.paused = False
        self.attempts = 0

    def __call__(self, dialog):
        if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", dialog) or self.attempts >= 2:
            return False
        if self.attempts and not self.wake:
            return False
        self.attempts += 1
        start = time.monotonic()
        payload = f"{dialog}\n{self.wake}\n{int(self.paused)}\n".encode()
        raw = assistant.audio.remote(CHECK, payload).decode("ascii", errors="replace").strip().split()
        if (
            not raw
            or len(raw) > 2
            or raw[0]
            not in {"ready", "recovered", "alarm", "media", "busy", "muted", "changed", "call", "native"}
        ):
            return False
        if len(raw) == 2:
            if not re.fullmatch("[a-zA-Z0-9_-]{1,128}", raw[1]) or (self.wake and self.wake != raw[1]):
                return False
            self.wake = raw[1]
        self.paused |= raw[0] == "recovered"
        if os.environ.get("LX06_HOME"):
            trace(
                os.environ["LX06_HOME"],
                "player_" + raw[0],
                ms=int(1000 * (time.monotonic() - start)),
                count=self.attempts,
            )
        return raw[0] in ("ready", "recovered")


def wait_for_player(dialog=""):
    return PlayerGate()(dialog)
