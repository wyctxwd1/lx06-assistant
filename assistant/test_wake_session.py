"""Offline wake channels and one-slot corrections. Never use existing account data."""

import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import skills
from agent import Agent
from agent_tools import TOOLS
from duplex import Conversation, Turn
from model_session import WakeCloud
from test_agent import call
from test_duplex import Player, Signal


class OnDemand(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0", LX06_KEYS=str(self.path)))
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("no hardware")))
        self.planner = self.enterContext(patch("assistant.respond"))
        self.send = Mock(return_value=skills.Outcome("已受理。", accepted=True))
        self.c = Conversation(
            self.path,
            lambda *_: None,
            frontend=Signal(),
            agent=True,
            execute=self.send,
            acquire=lambda: True,
            receipt=lambda *_: None,
        )
        self.c.gate.set()
        self.addCleanup(self.c.close)
        self.p = Player([])

    def ask(self, q, *steps):
        self.planner.side_effect = steps
        self.assertTrue(self.c.accept(self.p, q))
        self.c.pending.result(timeout=3)
        self.assertTrue(self.c.poll(self.p))
        self.c.mode = "playing"

    def answer_room(self, room, operation):
        return {
            "calls": [
                call(
                    7, "home_switch", device="living_light", power=operation, quote=room, after="report"
                )
            ]
        }

    def test_unknown_room_after_guessed_target(self):
        self.ask("帮我把灯关了", self.answer_room("把灯关了", "off"))
        self.assertIn("房间", self.c.turn.spoken)
        self.planner.assert_called_once()
        self.c.completed(time.monotonic())
        self.send.assert_not_called()
        self.ask("客厅的", self.answer_room("客厅的", "off"))
        self.assertEqual(self.send.call_args.args[0], skills.Skill("living_light_off"))
        self.c.completed(time.monotonic())
        self.assertNotIn("pending", self.c.book)

    def test_room_before_question_ends(self):
        self.ask("开一下灯", {"calls": [call(2, "clarify", field="light", question="客厅的灯吗？")]})
        self.assertIn("房间", self.c.turn.spoken)
        self.c.held = True
        self.ask("客厅", self.answer_room("客厅", "on"))
        self.assertEqual([item[0] for item in self.p.sent], ["speak", "interrupt", "speak"])
        self.assertEqual(self.send.call_args.args[0], skills.Skill("living_light_on"))
        self.assertIsNone(self.c.suspended)

    def test_question_cancel_and_no_replay(self):
        self.ask("开一下灯", {"answer": "你说的是哪个房间的？"})
        self.c.completed(time.monotonic())
        self.assertIn("pending", self.c.book)
        self.assertTrue(self.c.accept(self.p, "算了"))
        self.assertNotIn("pending", self.c.book)
        self.ask("客厅", self.answer_room("客厅", "on"), {"answer": "好。"})
        self.send.assert_not_called()

    def test_cannot_invent_permission(self):
        for q, room, power, until in [
            ("开一下灯", "客厅", "off", 30),
            ("帮我把灯关了", "卧室", "off", 30),
            ("灯关了吗", "客厅", "off", 30),
            ("那台灯关了", "客厅", "off", 30),
            ("如果把灯关了", "客厅", "off", 30),
            ("把灯关了", "好", "off", 30),
            ("把灯关了", "客厅", "off", -1),
            ("开一下灯", "客厅的先不动", "on", 15),
            ("帮我把灯关了", "客厅还是房间", "off", 15),
            ("把灯关了", "客厅开着吗", "off", 30),
        ]:
            with self.subTest(q=q, room=room, power=power):
                book = {"pending": {"field": "light", "question": q, "until": time.monotonic() + until}}
                req = Agent(Turn(room, self.path, book), self.c)
                with self.assertRaises(ValueError):
                    TOOLS["home_switch"].plan(
                        req,
                        dict(
                            device="living_light", power=power, quote="客厅" if "客厅" in room else room
                        ),
                    )

    def test_timer_detail_while_prompt_plays(self):
        self.ask("设个倒计时", {"answer": "要设多久？"})
        self.c.held = True
        self.ask(
            "五分钟",
            {"calls": [call(1, "set_timer", duration="五分钟", quote="五分钟", after="report")]},
        )
        self.assertEqual(self.send.call_args.args[0], skills.Skill("timer", "五分钟"))
        self.assertNotIn("release", [e[0] for e in self.p.sent])


class PrivateStreams(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, LX06_KEYS=tmp.name))
        self.gateway = WakeCloud(tmp.name)
        self.addCleanup(self.gateway.close)

    def test_concurrent_channels_with_no_key(self):
        def one(i):
            req = ({"snapshot": "bad"}, bytes(960000), {"voice": "bad", "text": "测试"})[i % 3]
            v = self.gateway.request(
                req, threading.Event(), time.monotonic() + 4, audio=self.fail if i % 3 == 2 else None
            )
            self.assertIn("error", v)
            self.assertEqual("读取范围" in v["error"], i % 3 == 0)
            return self.gateway.proc.pid

        with ThreadPoolExecutor(max_workers=3) as workers:
            self.assertEqual(len(set(workers.map(one, range(18)))), 1)

    def test_stop_while_idle_and_local_guards(self):
        g = self.gateway
        for samples in [b"", bytes(3201), bytes(960002)]:
            with self.assertRaises(ValueError):
                g.request(samples, threading.Event(), time.monotonic() + 2)
        self.assertIsNone(g.proc)
        stop = threading.Event()
        with self.assertRaises(TimeoutError):
            g.request({}, stop, time.monotonic() - 1)
        stop.set()
        with self.assertRaises(InterruptedError):
            g.request({}, stop, time.monotonic() + 2)
        self.assertIsNone(g.proc)
        g.close()
        with self.assertRaises(InterruptedError):
            g.request({}, threading.Event(), time.monotonic() + 2)
