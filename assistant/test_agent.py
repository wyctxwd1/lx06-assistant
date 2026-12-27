"""Mac voice runner tests. No live microphone, SSH or API calls."""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import assistant
import skills
from voice import wait_for_player
from agent import Agent, trace, history
from agent_tools import TOOLS
from duplex import Conversation, Turn
from recall import SessionMemory, WakeMemory
from test_duplex import Signal, Player, audioEvents


def call(i, tool, **args):
    return {"id": str(i), "name": tool, "args": json.dumps(args, ensure_ascii=False)}


TV = call(1, "home_switch", device="tv", power="on", quote="打开电视")
AC = call(2, "home_switch", device="ac", power="off", quote="关闭空调")
MORE = call(3, "resume_answer")
ACK = {"answer": "只播回执"}


class AgentTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.home = Path(d.name)
        self.enterContext(patch.dict(os.environ, LX06_PANEL="0"))
        self.enterContext(patch("assistant.audio.remote", side_effect=AssertionError("No SSH")))
        self.model = self.enterContext(patch("assistant.respond"))
        self.execute = Mock(return_value=skills.Outcome("仅提交。", accepted=True))
        self.acquire = Mock(return_value=True)
        self.c = Conversation(
            self.home,
            lambda *_: None,
            frontend=Signal(),
            recognize=lambda _: "请打开电视然后关闭空调",
            agent=True,
            execute=self.execute,
            acquire=self.acquire,
            receipt=lambda *_: None,
        )
        self.c.gate.set()
        self.addCleanup(self.c.close)
        self.p = Player([])

    def turn(self, q, *steps):
        self.model.side_effect = steps
        self.c.new_turn(q).result(timeout=2)
        self.c.poll(self.p)
        return self.c.turn.out

    def test_audio_hold_two_effects_and_release(self):
        tape = (
            [dict(kind="playing", n=1)]
            + audioEvents()
            + [dict(kind="tick")] * 50
            + [dict(kind="done", n=1)]
        )
        p = Player(tape)
        self.model.side_effect = [{"answer": "苏州有很多园林。"}, {"calls": [TV, AC]}, {"calls": [MORE]}]
        self.c.new_turn("介绍苏州").result(timeout=2)
        self.c.interact(p, self.c.turn)
        self.assertEqual([x[:2] for x in p.sent], [("speak", 1), ("hold", 1), ("release", 1)])
        self.assertEqual([x.args[0].action for x in self.execute.call_args_list], ["tv_on", "ac_off"])
        self.acquire.assert_called_once()
        messages = self.model.call_args.kwargs["step"]["messages"]
        self.assertEqual([m["tool_call_id"] for m in messages if m["role"] == "tool"], ["1", "2"])
        self.assertEqual(history(self.c.book)[-1]["Q"], "介绍苏州")

    def test_replace_preserves_no_hidden_instruction(self):
        self.turn("讲苏州", {"answer": "苏州园林。"})
        self.c.mode = "playing"
        self.c.held = True
        self.model.side_effect = [{"answer": "南京城墙。"}]
        self.c.accept(self.p, "等等改讲南京")
        self.c.pending.result(timeout=2)
        self.c.poll(self.p)
        self.assertEqual([v[:2] for v in self.p.sent], [("speak", 1), ("interrupt", 1), ("speak", 2)])
        self.assertNotIn("这句被打断", str(self.model.call_args))
        self.execute.assert_not_called()

    def test_batch_checks_all_first(self):
        for q, items in [
            ("打开电视", [TV, AC]),
            ("打开电视", [TV, dict(TV, id="2")]),
            ("开电视", [call(1, "shell")]),
            ("明天打开电视", [TV]),
            ("如果打开电视呢", [TV]),
            ("你会打开电视吗", [TV]),
            ("不要打开电视", [TV]),
            ("翻译打开电视", [TV]),
        ]:
            with self.subTest(q=q):
                self.turn(q, {"calls": items}, {"calls": items})
                self.execute.assert_not_called()

    def test_cancel_before_effect(self):
        self.c.gate.clear()
        self.model.side_effect = [{"calls": [TV]}]
        future = self.c.new_turn("打开电视")
        self.c.turn.abort()
        self.c.gate.set()
        future.result(timeout=2)
        self.execute.assert_not_called()

    def test_failed_action_stops_batch(self):
        self.execute.return_value = skills.Outcome("没收到确认。")
        out = self.turn("打开电视关闭空调", {"calls": [TV, AC, MORE]}, {"calls": [TV, AC]})
        self.assertEqual(out["answer"], "没收到确认。")
        self.execute.assert_called_once()

    def test_retry_cannot_repeat(self):
        self.turn("打开电视", {"calls": [TV]}, {"calls": [dict(TV, id="retry")]})
        self.turn("打开电视", {"calls": [TV]})
        self.execute.assert_called_once()

    def test_natural_clarification_consumed(self):
        self.turn("设个倒计时", {"answer": "要多久？"})
        self.c.completed(time.monotonic())
        self.assertIn("pending", self.c.book)
        out = self.turn(
            "五分钟", {"calls": [call(1, "set_timer", duration="五分钟", quote="五分钟")]}, ACK
        )
        self.assertNotIn("pending", out["state"])
        self.assertEqual(self.execute.call_args.args[0], skills.Skill("timer", "五分钟"))

    def test_expiry_skips_effect(self):
        self.turn("设个倒计时", {"calls": [call(1, "clarify", field="timer", question="多久？")]})
        self.c.completed(time.monotonic())
        self.c.book["pending"]["until"] = 0
        req = Agent(Turn("五分钟", self.home, self.c.book), self.c)
        with self.assertRaises(ValueError):
            TOOLS["set_timer"].plan(req, dict(duration="五分钟", quote="五分钟"))

    def test_ground_time(self):
        for k, q, v in [
            ("timer", "十五分钟倒计时", "五分钟"),
            ("alarm", "明早七点半叫我", "明早七点"),
            ("alarm", "七点叫我", "七点"),
            ("timer", "一个人等了五分钟", "五分钟"),
        ]:
            req = Agent(Turn(q, self.home), self.c)
            with self.assertRaises(ValueError):
                TOOLS["set_" + k].plan(req, {"duration" if k == "timer" else "time": v, "quote": q})
        self.turn("明早叫我起床", {"answer": "具体几点呢？"})
        self.c.completed(time.monotonic())
        self.turn("七点半", {"calls": [call(1, "set_alarm", time="明早七点半", quote="七点半")]}, ACK)
        self.assertEqual(self.execute.call_args.args[0].value, "明天早上七点半")

    def test_private_snapshot_stays_local(self):
        out = self.turn(
            "帮我巡检一下网络",
            {"calls": [call(1, "read_router", field="health")]},
            {"answer": "本地状态独有数字42。"},
            ACK,
        )
        self.assertIn("独有数字42", out["answer"])
        self.assertNotIn("独有数字42", str(self.model.call_args))
        self.assertFalse(history(out["state"]))

    def test_web_after_effect_never_grants_new_action(self):
        query = call(2, "search_public", query="苏州天气")
        out = self.turn(
            "打开电视并查苏州天气",
            {"calls": [TV, query]},
            {"answer": "小雨。", "links": ["https://example.org"]},
        )
        self.assertIn("小雨", out["answer"])
        self.assertIn("仅提交", out["answer"])
        self.assertEqual(self.model.call_count, 2)
        self.execute.assert_called_once()

    def test_memory_ttl_and_clear(self):
        book = {
            "Active": "a",
            "Topics": [
                {
                    "Name": "a",
                    "Turns": [
                        {"Q": "讲讲苏州", "A": "园林"},
                        {"Q": "打开电视", "A": "好", "Device": True},
                    ],
                }
            ],
        }
        with SessionMemory(self.home, ttl=0.08):
            m = WakeMemory(self.home, os.getpid())
            self.assertTrue(m.save(book))
            self.assertEqual(len(history(m.load())), 1)
            m.clear()
            self.assertFalse(m.available())
            m.save(book)
            time.sleep(0.11)
            self.assertFalse(m.load())
        self.assertFalse(list(self.home.iterdir()))

    def test_no_replay_from_recall(self):
        self.c.memo = Mock()
        self.c.memo.load.return_value = {
            "Active": "a",
            "Topics": [{"Name": "a", "Turns": [{"Q": "讲苏州", "A": "园林"}]}],
        }
        self.turn(
            "继续上次的", {"calls": [call(1, "recall_previous")]}, {"calls": [TV]}, {"answer": "苏州"}
        )
        self.assertNotIn("home_switch", str(self.model.call_args.kwargs["step"]["tools"]))
        self.execute.assert_not_called()

    def test_independent_alarm_and_tv(self):
        alarm = call(2, "set_alarm", time="明早七点", quote="明早七点叫我起床")
        self.turn("打开电视，然后明早七点叫我起床", {"calls": [TV, alarm]}, ACK)
        self.assertEqual([x.args[0].action for x in self.execute.call_args_list], ["tv_on", "alarm"])

    def test_private_web_blocked(self):
        for q in ["不要联网，随便聊聊", "我的地址是哪里"]:
            req = Agent(Turn(q, self.home), self.c)
            with self.assertRaises(ValueError):
                TOOLS["search_public"].plan(req, dict(query="查询位置"))

    def test_trace_redacts(self):
        with patch.dict(os.environ, LX06_PANEL="1"):
            trace(self.home, "tool", tool="home_switch", ms=3, private="住址", turn="文本")
            trace(self.home, "model", tool="sk-private", ok=True)
        file = self.home / "events.jsonl"
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertIn("home_switch", file.read_text())
        self.assertNotRegex(file.read_text(), "住址|文本|private")

    def test_player_script_syntax(self):
        with patch.object(assistant.audio, "remote", return_value=b"ready") as remote:
            self.assertFalse(wait_for_player(";invalid"))
            remote.assert_not_called()
            self.assertTrue(wait_for_player("test_2"))
            subprocess.run(["/bin/sh", "-n"], input=remote.call_args.args[0], text=True, check=True)
