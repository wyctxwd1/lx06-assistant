"""Simulate paired and infrared-only devices. No real API calls or hardware."""

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import skills
from agent_tools import TOOLS
from duplex import Conversation
from home_port import Home
from test_agent import call
from test_duplex import Player, Signal


def plan(q, device="living_light", power="off", tool="home_ensure_power", quote=None):
    req = SimpleNamespace(q=q, restricted=False, recent=(), clarified=lambda field: False)
    return TOOLS[tool].plan(req, dict(device=device, power=power, quote=quote or q, after="report"))


Q = "如果客厅灯还亮着，就把它关掉。"


class LightContract(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("no real devices")))
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0"))
        self.gateway = Home(self.path)
        self.gateway.config = self.path
        self.client = self.gateway._call = Mock()
        self.stop = threading.Event()
        self.cmd = plan(Q).data

    def test_ensure_is_local_no_infrared(self):
        self.assertEqual(self.cmd.action, "living_light_off")
        self.assertTrue(self.cmd.require_read)
        with self.assertRaises(ValueError):
            skills.packet(self.cmd, 22)
        self.gateway.config = self.path / "unbound"
        self.assertFalse(self.gateway.apply(self.cmd, self.stop, lambda: True).verified)
        self.client.assert_not_called()
        self.assertTrue(plan("电视如果关了就帮我打开", "tv", "on").data.require_read)
        self.assertTrue(plan("如果空调还开着就关了，然后接着讲", "ac", "off").data.require_read)

    def test_never_infer_or_drop_a_condition(self):
        for q in [
            "如果书房灯还亮着，就把它关掉",
            "等我走后如果客厅灯还亮着就关掉",
            "如果客厅灯还亮着，就把空调关掉",
            "如果客厅灯还亮着你能关掉吗",
            "客厅灯开着吗",
            "如果客厅灯还亮着就关掉这句话怎么翻译",
            "如果客厅灯还亮着就不要关掉",
            "如果客厅灯还亮着，就关掉电视",
            "如果客厅灯关了就打开",
        ]:
            with self.subTest(q=q), self.assertRaises(ValueError):
                plan(q)
        for q in [Q, "客厅灯还亮着就关掉", "先看看客厅灯没关就关掉", "我担心客厅灯关了", "客厅灯关着呢"]:
            with self.subTest(q=q), self.assertRaises(ValueError):
                plan(q, tool="home_switch")
        with self.assertRaises(ValueError):
            plan(Q, power="on")
        with self.assertRaises(ValueError):
            plan(Q, device="tv")
        with self.assertRaises(ValueError):
            plan(Q, quote="关掉")

    def test_no_write_on_match_or_incomplete_observation(self):
        for status in [
            "verified",
            "error",
            "unsupported",
            "unknown",
            "blocked",
            "unbound",
            "read",
            "accepted",
        ]:
            self.client.reset_mock()
            self.client.return_value = dict(status=status, message="状态反馈。")
            got = self.gateway.apply(self.cmd, self.stop, lambda: True)
            self.assertIsNotNone(got)
            self.assertEqual(got.verified, status == "verified")
            self.assertEqual([c.args[0]["op"] for c in self.client.call_args_list], ["compare"])

    def test_compare_then_one_write_and_recheck_scope(self):
        for second in [False, True]:
            self.client.reset_mock()
            self.client.side_effect = [
                dict(status="different", message="不同"),
                dict(status="verified", message="已回读。"),
            ]
            guard = Mock(side_effect=[True, second])
            got = self.gateway.apply(self.cmd, self.stop, guard)
            self.assertEqual(got.verified, second)
            self.assertEqual(guard.call_count, 2)
            self.assertEqual(
                [c.args[0]["op"] for c in self.client.call_args_list],
                ["compare", "set"] if second else ["compare"],
            )
            self.assertTrue(all(not c.args[0]["value"] for c in self.client.call_args_list))

    def test_unpaired_never_hands_off_or_resumes_success(self):
        with patch(
            "assistant.respond",
            return_value={
                "calls": [
                    call(
                        1,
                        "home_ensure_power",
                        device="living_light",
                        power="off",
                        quote=Q,
                        after="resume",
                    )
                ]
            },
        ):
            provider = Mock()
            c = Conversation(
                self.path,
                lambda *_: None,
                frontend=Signal(),
                agent=True,
                execute=provider,
                acquire=lambda: True,
                receipt=lambda *_: None,
            )
            self.addCleanup(c.close)
            c.gate.set()
            c.devices = None
            c.new_turn(Q).result(timeout=3)
            self.assertTrue(c.poll(Player([])))
            self.assertNotIn("resume", c.turn.out)
            self.assertIn("没有操作", c.turn.out["answer"])
            provider.assert_not_called()
