"""Bind successive original XiaoAI actions to the same still-live voice session.
Only in-memory opaque IDs travel over stdin. Never reuse a previous utterance.
"""

import re
import time
from pathlib import Path

# Each mibrain ai_service replaces the stock physical-recognition log.
# Take a receipt only from a NEW Nlp.Request with the exact submitted label.
# An older receipt is never valid in another duplex worker or after a wake.
GUARD = r"""
IFS= read -r expected
IFS= read -r folder
IFS= read -r wake_id
IFS= read -r previous
events=/tmp/mico_aivs_lab/event.log
log=/tmp/mico_aivs_lab/instruction.log
header() { printf '%s\n' "$1" | jsonfilter -e "$2" 2>/dev/null || :; }
request() { grep '"Nlp"' "$events" | grep '"Request"' | tail -n 1 || :; }
wake() { grep 'SpeechWakeup' "$events"|grep '"Wakeup"'|tail -n 1|jsonfilter -e '@.header.id' 2>/dev/null || :; }
is_live() {
    for p in $(pidof route 2>/dev/null || :); do
        test "$(readlink /proc/$p/exe 2>/dev/null || :)" = "/tmp/$folder/route" || continue
        args=$(tr '\000' '\n' </proc/$p/cmdline | tail -n +2)
        if [ "$args" = "$(printf 'duplex\n%s' "$expected")" ];then return 0;fi
    done
    return 1
}
latest() { grep 'RecognizeResult' "$log"|tail -n 1|jsonfilter -e '@.header.dialog_id' 2>/dev/null || :; }
same_session() {
    test -s "$events" && test -s "$log" && is_live || return 1
    latest_id=$(latest)
    current_wake=$(wake)
    if [ -n "$latest_id" ];then
        test "$latest_id" = "$expected" && test -n "$wake_id" && test "$current_wake" = "$wake_id"
        return
    fi
    test -z "$current_wake" && test -n "$previous" || return 1
    if grep -q 'RecognizeResult' "$log" || grep -q 'SpeechWakeup' "$events";then return 1;fi
    test "$(header "$(request)" '@.header.id')" = "$previous" &&
    grep -Fq -e "$previous" "$log" && test -z "$(latest)" && test -z "$(wake)"
}
before=$(header "$(request)" '@.header.id')
same_session || { echo scoped_denied; exit 0; }
"""
RECEIPT = r"""
code=$(printf '%s\n' "$res" | jsonfilter -e '@.code' 2>/dev/null || :)
if [ "$code" != 0 ];then echo scoped_unknown; exit 0;fi
label=$(header "$payload" '@.nlp_text')
if [ -z "$label" ];then echo scoped_ok; exit 0; fi
n=0
while [ "$n" -lt 6 ];do
    entry=$(request)
    new=$(header "$entry" '@.header.id')
    if [ -n "$new" ] && [ "$new" != "$before" ] &&
       [ "$(header "$entry" '@.header.namespace')" = Nlp ] &&
       [ "$(header "$entry" '@.header.name')" = Request ] &&
       [ "$(header "$entry" '@.payload.query')" = "$label" ] &&
       grep -Fq -e "$new" "$log" && test -z "$(wake)" && is_live;then
        printf 'scoped_ok %s\n' "$new";exit 0
    fi
    n=$((n+1)); sleep 0.08
done
echo scoped_unbound
"""


class ScopeExpired(RuntimeError):
    pass


class ActionScope:
    def __init__(self, folder, dialog, wake_id, home):
        if not re.fullmatch(r"lx06-voice\.[A-Za-z0-9]{6,18}", folder) or not all(
            re.fullmatch("[a-zA-Z0-9_-]{1,128}", v) for v in (dialog, wake_id)
        ):
            raise ValueError("无效的本次会话")
        self.folder = folder
        self.dialog = dialog
        self.wake = wake_id
        self.home = Path(home)
        self.previous = ""
        self.start = time.monotonic()
        self.closed = False

    def send(self, method, data, dialog):
        from skills import rpc

        if self.closed or dialog != self.dialog or time.monotonic() - self.start >= 300:
            raise ScopeExpired
        return rpc(method, data, dialog, scope=self)

    def current(self):
        """A separate provider also needs a live, unmuted, matching wake."""
        from skills import SAFE, audio

        if self.closed or time.monotonic() - self.start >= 300:
            return False
        res = audio.remote(SAFE + GUARD + "\necho scoped_live\n", self.prefix().encode())
        return res.strip() == b"scoped_live" and not self.closed

    def prefix(self):
        return "\n".join([self.dialog, self.folder, self.wake, self.previous, ""])

    def accept(self, raw):
        from diagnostics import trace

        parts = raw.split()
        if parts == [b"scoped_denied"]:
            trace(self.home, "action_expired")
            self.closed = True
            raise ScopeExpired
        if parts == [b"scoped_unbound"]:
            self.previous = ""
            trace(self.home, "receipt_unbound")
            return True
        if parts == [b"scoped_ok"]:
            return True
        if (
            len(parts) == 2
            and parts[0] == b"scoped_ok"
            and re.fullmatch(rb"[a-zA-Z0-9_-]{1,128}", parts[1])
        ):
            self.previous = parts[1].decode("ascii")
            trace(self.home, "receipt_bound")
            return True
        self.previous = ""
        trace(self.home, "receipt_unknown")
        return False
