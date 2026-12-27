"""Offline tests for the LX06 speaker's streaming response arriving late."""

import os
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from duplex import Conversation
from test_duplex import Signal, Player
from playback_gate import CHECK, PlayerGate


class GateTest(unittest.TestCase):
    def simulate(self, case):
        # No hardware access. Stub all device calls and replace the log paths.
        with tempfile.TemporaryDirectory() as tmp:
            script = (
                CHECK.replace("/tmp/mico_aivs_lab/", "./")
                .replace("/tmp/mipns/mute", "./mute")
                .replace("/usr/bin/voip_helper", "voip_helper")
            )
            shim = r"""
voip_helper(){ echo idle; }
pidof(){ return 1; }
sleep(){
    if [ "$n" = 3 ];then
        echo 'd1 SpeechSynthesizer "Speak"' >> instruction.log
        echo 1 > player
        case "$case_name" in
          music) echo 'd1 "AudioPlayer"' >> instruction.log;;
          muted) touch mute;;
          alarm) touch alarm;;
          wake) echo 'SpeechWakeup "Wakeup" w2' >> event.log;;
          dialog) echo 'RecognizeResult d2' >> instruction.log;;
        esac
    fi
}
ubus(){
    if [ "$5" = player_play_operation ];then
        echo pause >> actions
        echo 2 > player
    else
        cat player
    fi
}
jsonfilter(){
    case "$2" in
        *.id|*.dialog_id) awk '{print $NF}';;
        *.is_alarm) if [ -e alarm ];then echo 1;else echo 0;fi;;
        *.mdplay_status) echo 0;;
        *) cat;;
    esac
}
echo 'RecognizeResult d1' > instruction.log
echo 'SpeechWakeup "Wakeup" w1' > event.log
echo 3 > player
"""
            ret = subprocess.run(
                ["/bin/sh", "-c", shim + script],
                input="d1\n\n0\n",
                text=True,
                cwd=tmp,
                env={"PATH": "/usr/bin:/bin", "case_name": case},
                check=True,
                capture_output=True,
                timeout=6,
            )
            p = Path(tmp) / "actions"
            return ret.stdout.split()[0], p.read_text().splitlines() if p.exists() else []

    def test_late_speech(self):
        self.assertEqual(self.simulate("tts"), ("recovered", ["pause"]))

    def test_do_not_pause(self):
        for case, expected in (
            ("music", "native"),
            ("muted", "muted"),
            ("alarm", "alarm"),
            ("wake", "changed"),
            ("dialog", "changed"),
        ):
            with self.subTest(case=case):
                self.assertEqual(self.simulate(case), (expected, []))

    def test_once_per_wake(self):
        with patch(
            "assistant.audio.remote", side_effect=[b"recovered wake1", b"changed wake2"]
        ) as remote:
            check = PlayerGate()
            self.assertTrue(check("d1"))
            self.assertFalse(check("d1"))
            self.assertFalse(check("d1"))
            self.assertEqual(remote.call_args.args[1], b"d1\nwake1\n1\n")
            self.assertEqual(remote.call_count, 2)


class Link(Player):
    def __init__(self, status, events=()):
        self.status = status
        super().__init__(events)

    def wait_ready(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class LinkTest(unittest.TestCase):
    def attempt(self, first, repeat):
        other = Link("ready", [{"kind": "playing", "n": 1}, {"kind": "done", "n": 1}])
        check = Mock(return_value=True)
        execute = Mock(side_effect=AssertionError("no device"))
        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, LX06_PANEL="0"),
            patch("duplex.SpeakerLink.connect", side_effect=[first, other]) as connect,
            patch("assistant.respond", return_value={"answer": "介绍一下苏州。"}) as model,
        ):
            c = Conversation(
                td,
                lambda *_: None,
                frontend=Signal(),
                recognize=lambda _: "",
                agent=True,
                execute=execute,
            )
            c.launch("介绍苏州", "d1", "folder", check)
            model.assert_called_once()
            execute.assert_not_called()
            self.assertEqual(connect.call_count, 1 + int(repeat))
            self.assertEqual(check.call_count, 1 + int(repeat))
            if repeat:
                self.assertEqual([m[:2] for m in other.sent], [("speak", 1)])

    def test_gate_retry(self):
        self.attempt(Link("gate_busy"), True)
        self.attempt(Link("ready", [{"kind": "busy"}]), True)

    def test_no_replay_after_speech(self):
        self.attempt(Link("ready", [{"kind": "playing", "n": 1}, {"kind": "busy"}]), False)
        for state in ["muted", "call", "unmounted", "disconnected", "expired"]:
            self.attempt(Link(state), False)
