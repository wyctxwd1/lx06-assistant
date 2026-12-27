"""Replay stock log rotation against a fake speaker. Never opens SSH."""

import os
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
import subprocess

import action_scope
import skills


class BoundActions(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0"))
        self.scope = action_scope.ActionScope("lx06-voice.ABC123", "dia1", "w1", self.dir)
        self.put("event.log", {"header": {"id": "w1", "namespace": "SpeechWakeup", "name": "Wakeup"}})
        self.put("instruction.log", {"header": {"dialog_id": "dia1", "name": "RecognizeResult"}})
        self.put("status", "ready")
        self.enterContext(patch("skills.audio.remote", side_effect=self.fake))
        (self.dir / "cmdline").write_bytes(b"/tmp/lx06-voice.ABC123/route\0duplex\0dia1\0")

    def put(self, file, val):
        (self.dir / file).write_text(json.dumps(val, ensure_ascii=False) + "\n")

    def fake(self, cmd, payload):
        self.assertTrue(cmd.startswith(skills.SAFE))
        self.assertNotIn("打开电视", cmd)
        # These functions only manipulate the temporary fixture.
        stub = r"""
set -eu
pidof(){ echo 123; }
readlink(){ echo /tmp/lx06-voice.ABC123/route; }
sleep(){ :; }
jsonfilter(){ jq -er "$2" |head -1; }
ubus(){
    echo x >> calls
    id=new$(wc -l <calls|tr -d ' ')
    jq -cn --arg id "$id" --argjson request "$6" '{header:{id:$id,name:"Request",namespace:"Nlp"},payload:{query:$request.nlp_text}}' >event.log
    echo "$id" >instruction.log
    echo '{"code":0}'
}
"""
        code = stub + cmd[len(skills.SAFE) :].replace("/tmp/mico_aivs_lab/", "./").replace(
            "/proc/$p/cmdline", "cmdline"
        ).replace("jsonfilter -e '@.", "jsonfilter -e '.").replace("'@.", "'.")
        p = subprocess.run(
            ["/bin/sh", "-c", code],
            input=payload,
            env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin"},
            cwd=self.dir,
            timeout=5,
            capture_output=True,
            check=True,
        )
        return p.stdout

    def issue(self, action):
        return self.scope.send(*skills.packet(skills.Skill(action), 30), "dia1")

    def test_rotated_same_session(self):
        for i, k in enumerate(["tv_on", "ac_off", "living_light_on"], 1):
            self.assertTrue(self.issue(k))
            self.assertEqual(self.scope.previous, f"new{i}")
        self.assertEqual((self.dir / "calls").read_text().count("x"), 3)

    def test_new_wake(self):
        self.issue("tv_on")
        self.put("event.log", {"header": {"id": "w2", "namespace": "SpeechWakeup", "name": "Wakeup"}})
        with self.assertRaises(action_scope.ScopeExpired):
            self.issue("ac_off")
        self.assertEqual((self.dir / "calls").read_text().count("x"), 1)

    def test_foreign_receipt(self):
        self.issue("tv_on")
        self.put("instruction.log", {"header": {"dialog_id": "foreign", "name": "RecognizeResult"}})
        with self.assertRaises(action_scope.ScopeExpired):
            self.issue("ac_off")

    def test_stale_duplex(self):
        self.issue("tv_on")
        (self.dir / "cmdline").write_bytes(b"route\0duplex\0other\0")
        with self.assertRaises(action_scope.ScopeExpired):
            self.issue("ac_off")

    def test_voice_uses_chain_for_batch(self):
        from duplex import Conversation
        from test_duplex import Player, Signal, audioEvents
        from test_agent import TV, AC, MORE

        def check(dialog):
            return True

        check.wake = "w1"

        class Stub(Player):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

            def wait_ready(self):
                return "ready"

        p = Stub([dict(kind="playing", n=1)] + audioEvents() + [dict(kind="tick")] * 1000)
        old = self.fake

        def with_state(cmd, payload=b""):
            if cmd == skills.STATE:
                return b"3 25"
            return old(cmd, payload)

        with (
            patch.object(skills.audio, "remote", side_effect=with_state),
            patch("duplex.SpeakerLink.connect", return_value=p),
            patch("assistant.respond", side_effect=[{"answer": "苏州。"}, {"calls": [MORE, TV, AC]}]),
        ):
            c = Conversation(
                self.dir,
                lambda _: None,
                frontend=Signal(),
                recognize=lambda _: "打开电视关闭空调",
                agent=True,
                acquire=lambda: True,
            )
            c.launch("介绍苏州", "dia1", "lx06-voice.ABC123", check)
            self.assertTrue(c.scope.closed)
            self.assertEqual(c.scope.previous, "new2")
            self.assertEqual([op for op, _, _ in p.sent], ["speak", "hold", "release"])
            self.assertEqual((self.dir / "calls").read_text().count("x"), 2)

    def test_ended_session(self):
        self.scope.closed = True
        with self.assertRaises(action_scope.ScopeExpired):
            self.issue("tv_on")
        self.assertFalse((self.dir / "calls").exists())

    def test_unverified_no_retry(self):
        self.assertFalse(self.scope.accept(b"failure"))
        self.assertTrue(self.scope.accept(b"scoped_unbound"))
        self.assertFalse(self.scope.previous)
