"""Cloud, control, and fresh interruption cases. No real network, speaker or key."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import skills
from duplex import Conversation, Turn
from home_port import Home
from test_agent import MORE, TV
from test_duplex import Player, Signal, audioEvents


class Gateway(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.remote = self.enterContext(
            patch("assistant.audio.remote", side_effect=AssertionError("hardware access"))
        )
        self.g = Home(self.dir)
        self.g.config = self.dir
        self.stop = threading.Event()
        self.cmd = skills.Skill("living_light_on")

    def test_provider_selection(self):
        stub = Mock()
        self.g._call = stub
        self.assertFalse(self.g.apply(self.cmd, self.stop, lambda: False).accepted)
        stub.assert_not_called()
        stub.return_value = {"status": "unbound", "message": "无"}
        self.assertIsNone(self.g.apply(self.cmd, self.stop, lambda: True))
        for code in ("accepted", "unknown", "blocked", "error", "verified"):
            stub.return_value = {"status": code, "message": "回执"}
            out = self.g.apply(self.cmd, self.stop, lambda: True)
            self.assertIsNotNone(out)
            self.assertEqual(out.verified, code == "verified")
            self.assertEqual(out.accepted, code == "accepted")
            self.assertEqual(
                stub.call_args.args[0],
                {"op": "set", "target": "living_light", "field": "power", "value": True},
            )
        stub.side_effect = TimeoutError
        result = self.g.apply(self.cmd, self.stop, lambda: True)
        self.assertIsNotNone(result)
        self.assertFalse(result.accepted)
        self.stop.set()
        self.assertFalse(self.g.apply(self.cmd, self.stop, lambda: True).verified)
        self.assertEqual(stub.call_count, 7)

    def test_unbound_portable_binary(self):
        with patch.dict(os.environ, HOME=str(self.dir)):
            self.assertIn("还没绑定", self.g.read("ac", "power", self.stop))
            self.assertFalse((self.dir / ".config").exists())

    def test_no_double_dispatch(self):
        c = Conversation(
            self.dir,
            lambda *_: None,
            frontend=Signal(),
            recognize=lambda _: "",
            agent=True,
            acquire=lambda: True,
        )
        self.addCleanup(c.close)
        c.gate.set()
        c.scope = Mock()
        c.devices = self.g
        c.execute = Mock()
        self.g._call = Mock(side_effect=TimeoutError)
        self.assertFalse(c.inline_action(self.cmd, self.stop).verified)
        c.inline_action(self.cmd, self.stop)
        self.g._call.assert_called_once()
        c.execute.assert_not_called()

    def test_read_never_writes(self):
        for q in [
            "电视打开了吗",
            "电视开了没",
            "家里电视是不是开着",
            "帮我查一下电视开了没有",
            "电视开没开",
            "我只是举例，打开电视",
            "我说过打开电视吗",
            "他说要打开电视",
            "不要打开电视",
            "为什么打开电视",
            "怎么打开电视",
        ]:
            with self.subTest(q=q):
                from agent_tools import home

                req = Mock(q=q, restricted=False)
                quote = "打开电视" if "打开电视" in q else q
                with self.assertRaises(ValueError):
                    home(req, "tv", "on", quote)


class Floor(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0"))
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("hardware")))
        self.model = self.enterContext(patch("assistant.respond"))
        self.run_effect = Mock(return_value=skills.Outcome("已提交", accepted=True))
        self.c = Conversation(
            self.temp.name,
            lambda *_: None,
            frontend=Signal(),
            recognize=lambda _: "改成上海",
            agent=True,
            execute=self.run_effect,
            acquire=lambda: True,
        )
        self.c.gate.set()
        self.addCleanup(self.c.close)
        self.p = Player([])

    def test_already_listening_while_first_model_is_busy(self):
        # No speaker playback until the replacement answer. An old model
        # response arriving after a barge cannot execute its device call.
        released = threading.Event()

        def steps(q, *a, **kwargs):
            if q == "介绍苏州":
                released.set()
                if not kwargs["cancel"].wait(2):
                    raise AssertionError("not cancelled")
                return {"calls": [TV]}
            return {"answer": "上海有外滩。"}

        self.model.side_effect = steps
        c = self.c
        c.new_turn("介绍苏州")
        self.assertTrue(released.wait(1))
        p = Player(audioEvents() + [{"kind": "tick"}] * 30)
        c.interact(p, c.turn, early=True)
        self.assertEqual(p.sent[0][0], "listen")
        self.assertEqual([m[2] for m in p.sent if m[0] == "speak"], ["上海有外滩。"])
        self.run_effect.assert_not_called()

    def test_done_concurrent_with_resume(self):
        c = self.c
        c.turn = Turn("介绍苏州", c.home, c.book)
        c.turn.local("苏州有园林。")
        c.say(self.p)
        c.mode = "playing"
        c.held = True
        old = c.turn
        self.model.return_value = {"calls": [TV, MORE]}
        c.accept(self.p, "打开电视")
        c.pending.result(timeout=3)
        c.suspended = (old, "done", 1)
        self.assertTrue(c.poll(self.p))
        self.assertEqual(c.mode, "waiting")
        self.assertEqual(self.run_effect.call_count, 1)
        self.assertFalse(any(m[0] == "release" for m in self.p.sent))

    def test_switch_then_media_keeps_authority_until_drained(self):
        c = self.c
        c.dialog = "first"
        c.turn = Turn("放首歌", c.home, c.book)
        c.scope = Mock()
        c.scope.previous = "post-action"
        link = Mock(supports_transfer=True)
        calls = []
        link.drain_for_media.side_effect = lambda n: calls.append("drain") or True

        def run_effect(skill, **kw):
            calls.append("execute")
            self.assertIs(kw["send"], c.scope.send)
            return skills.Outcome("已有播放", playing=True, verified=True)

        c.execute = run_effect
        c.action = (skills.Skill("play_music"), False)
        c.transfer_media(link)
        c.commit_action()
        self.assertEqual(calls, ["drain", "execute"])
        c.action = (skills.Skill("play_music"), False)
        link.drain_for_media.side_effect = lambda n: False
        c.transfer_media(link)
        c.commit_action()
        self.assertEqual(calls, ["drain", "execute"])

    def test_mixed_packets_match_uncompressed(self):
        import numpy as np

        from bench_conversation import packet
        from duplex_audio import FrontEnd, pcm

        f1 = FrontEnd()
        f2 = FrontEnd()
        r = np.random.default_rng(210)
        for _ in range(125):
            signal = pcm(r.normal(0, 50, (320, 8)))
            x = f1.process(signal.tobytes())
            y = f2.process(packet(signal))
            np.testing.assert_array_equal(x[0], y[0])
            self.assertEqual(x[1:], y[1:])
